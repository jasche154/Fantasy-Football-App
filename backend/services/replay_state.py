"""Replay League: a game's settings and state as frozen data, their JSON form, seeded randomness and the store.

Everything here is immutable. Engine modules take a `State` and return a new one (`dataclasses.replace`);
mappings are read-only (`MappingProxyType`) and lists become tuples when a record is built, so a state can
be shared and cached safely. `to_json` / `state_from_json` round-trip exactly (tuples, int keys, None);
because the mappings are proxies, use them rather than `dataclasses.asdict`, `copy.deepcopy` or pickle.
A key missing from saved JSON takes its default, so leagues saved before a field existed still load.

Weeks are always real NFL weeks. A league with `start_week` K > 1 ("jump in now") drafts in week K on what
was known before it (`draft_week`), schedules weeks K..regular_season_weeks only and has results from week
K on; the NFL weeks before K are history, not league weeks.
"""
import json
import re
import types
import typing
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass, replace
from functools import lru_cache
from numbers import Integral, Real
from types import MappingProxyType

import numpy as np
from sqlalchemy import delete as sql_delete, select
from sqlalchemy.orm import Session

from database.models import ReplayLeague, ReplaySeasonData
from database.models.base import utc_now
from services import replay_adp_format, replay_scoring
from services.replay_scoring import ScoringRules
from services.replay_slots import DYNASTY_BENCH_MAX, SLOTS, STANDARD as DEFAULT_STARTERS  # noqa: F401 (re-exported)
from services.scoring import POINTS_PER_RECEPTION

WAIVER_MODES = ("wednesday", "faab", "none")
FAAB_BUDGET = 100                         # whole dollars per team per season ("faab" waivers)
VALID_TEAMS = (4, 6, 8, 10, 12, 14, 16)
PLAYOFF_TEAMS_RANGE = (4, 8)              # title bracket sizes (capped at the league size)
USER_TRADE_MULTIPLE = MappingProxyType({"normal": 1.00, "hard": 1.08})   # value a CPU needs back from the USER
DRAFT_CHAOS_SCALE = MappingProxyType({"normal": 1.0, "hard": 0.5})       # on a CPU's Team.chaos in the draft
DIFFICULTIES = tuple(USER_TRADE_MULTIPLE)
MAX_TRADES_PER_WEEK = 3                   # accepted trades a CPU may make in a week (the user has no cap)
RETRADE_LOCK_WEEKS = 2                    # a traded player can't be traded again for this many weeks
STATE_VERSION = 1                         # the "v" in a saved state's JSON
MODES = ("redraft", "dynasty", "keeper")  # one season; rosters kept for good + a rookie draft; keep N, redraft the rest
ROOKIE_ROUNDS_RANGE = (3, 5)              # a dynasty league's yearly rookie draft
ROOKIE_ORDERS = ("standings", "lottery")  # worst record first, or a weighted draw among the non-playoff teams
KEEPERS_RANGE = (1, 6)                    # players a keeper league's team may keep
KEEPER_COSTS = ("free", "round")          # keepers use the first rounds, or each costs the round he was drafted in
IR_SLOTS_RANGE = (1, 3)
TAXI_RANGE = (0, 5)                       # taxi squad spots per team (dynasty only; services/replay_taxi)
Matchups = tuple[tuple[int, int], ...]    # one week: ((home team id, away team id), ...)
_FROZEN = (int, float, str, bool, type(None), tuple, MappingProxyType)


def _freeze(value):
    """Read-only copy: a mapping becomes a proxy over a private dict, a list a tuple (recursively). Tuples and
    proxies are taken as already frozen (cheap `replace`): build nested data from tuples, not lists in tuples."""
    if type(value) in _FROZEN:
        return value
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


class _Record:
    """Base of every state dataclass: freezes its containers once, at construction."""

    def __post_init__(self) -> None:
        for spec in fields(self):
            object.__setattr__(self, spec.name, _freeze(getattr(self, spec.name)))


@dataclass(frozen=True)
class Settings(_Record):
    season: int
    teams: int = 12
    scoring: str = "half"
    starters: Mapping[str, int] = field(default_factory=lambda: DEFAULT_STARTERS, hash=False)
    bench: int = 6
    draft_slot: int = 1                      # the user's first-round pick, 1-based
    waiver_mode: str = "wednesday"           # "wednesday" | "faab" | "none" (always free agency)
    regular_season_weeks: int = 14
    playoff_teams: int = 4                   # playoffs are the playoff_rounds() weeks after the regular season
    trade_deadline_week: int = 11            # the last week traded in, plus its waiver phase (`trades_open`)
    season_hidden: bool = False              # reserved; not used in v1
    difficulty: str = "normal"               # "normal" | "hard": see USER_TRADE_MULTIPLE, DRAFT_CHAOS_SCALE
    scoring_rules: ScoringRules | None = None   # custom key settings on top of `scoring`; None = the preset as is
    adp_format: str = "ppr"                  # the ADP list it drafts from, fixed at creation (replay_adp_format.wanted);
                                             # leagues saved before there were several lists read "ppr"
    start_week: int = 1                      # the first week this league plays; > 1 = it was drafted mid-season
    sim_from: int | None = None              # the first simulated NFL week of its season (None: all real)
    live_only: bool = False                  # a live league that never plays a simulated week: it waits for the
                                             # real games and refreshes (services/replay_refresh); old saves: False
    mode: str = "redraft"                    # MODES; old saves: redraft. `season` is the season being played: a
                                             # dynasty or keeper league moves it on at each rollover
    rookie_rounds: int = 4                   # dynasty: rounds of the yearly rookie draft (linear)
    rookie_order: str = "standings"          # dynasty: ROOKIE_ORDERS
    keepers: int = 3                         # keeper: most players a team keeps into the next season
    keeper_cost: str = "free"                # keeper: KEEPER_COSTS
    ir_slots: int = 1                        # IR spots per team; old saves: 1
    taxi: int = 0                            # dynasty: taxi squad spots per team (replay_taxi); 0 = none, old saves

    def __post_init__(self) -> None:
        super().__post_init__()
        _validate(self)

    @property
    def roster_size(self) -> int:
        return sum(self.starters.values()) + self.bench

    rounds = roster_size                     # the draft: one pick per roster spot

    @property
    def end_week(self) -> int:
        return self.regular_season_weeks + playoff_rounds(self.playoff_teams)


def draft_week(settings: Settings) -> int:
    """The week a league drafts in (`State.week` during its draft): 0, preseason, for a league that plays from
    week 1; `start_week` for one that jumps in mid-season, drafting on everything known before that week."""
    return 0 if settings.start_week == 1 else settings.start_week


def playoff_rounds(playoff_teams: int) -> int:
    """Weeks of playoffs: a 4-team bracket is 2 rounds, 5-8 teams (with byes) 3."""
    return 2 if playoff_teams <= 4 else 3


def default_playoff_teams(teams: int) -> int:
    return 4 if teams < 10 else 6 if teams < 14 else 8


def _validate(s: Settings) -> None:
    unknown = sorted(set(s.starters) - set(SLOTS))
    checks = (
        (s.scoring in POINTS_PER_RECEPTION, f"Unknown scoring '{s.scoring}'. Valid: {sorted(POINTS_PER_RECEPTION)}"),
        (s.waiver_mode in WAIVER_MODES, f"Unknown waiver mode '{s.waiver_mode}'. Valid: {list(WAIVER_MODES)}"),
        (s.difficulty in DIFFICULTIES, f"Unknown difficulty '{s.difficulty}'. Valid: {list(DIFFICULTIES)}"),
        (s.teams in VALID_TEAMS, f"A league has {', '.join(map(str, VALID_TEAMS[:-1]))} or {VALID_TEAMS[-1]} teams."),
        (1 <= s.draft_slot <= s.teams, f"Draft slot must be between 1 and {s.teams}."),
        (PLAYOFF_TEAMS_RANGE[0] <= s.playoff_teams <= min(PLAYOFF_TEAMS_RANGE[1], s.teams),
         f"A {s.teams}-team league has a {s.teams}-team playoff." if s.teams <= PLAYOFF_TEAMS_RANGE[0] else
         f"Playoff teams must be between {PLAYOFF_TEAMS_RANGE[0]} and {min(PLAYOFF_TEAMS_RANGE[1], s.teams)}."),
        (not unknown, f"Unknown lineup slots {unknown}. Valid: {list(SLOTS)}"),
        (s.bench >= 0 and min(s.starters.values(), default=0) >= 0, "Starter and bench counts can't be negative."),
        # a league's own bound by mode (replay_slots.bench_max) is the create body's: engine tests use other benches
        (s.bench <= DYNASTY_BENCH_MAX, f"A league has at most {DYNASTY_BENCH_MAX} bench spots."),
        (s.scoring_rules is None or not replay_scoring.problem(s.scoring_rules),
         s.scoring_rules and replay_scoring.problem(s.scoring_rules)),
        (s.adp_format in replay_adp_format.FORMATS,
         f"Unknown ADP list '{s.adp_format}'. Valid: {list(replay_adp_format.FORMATS)}"),
        (s.regular_season_weeks >= 1, "The regular season needs at least one week."),
        (s.trade_deadline_week <= s.regular_season_weeks,
         f"The trade deadline (week {s.trade_deadline_week}) must be in the {s.regular_season_weeks}-week regular season."),
        (s.start_week >= 1, "The first week can't be before week 1."),
        (s.start_week == 1 or s.start_week <= s.regular_season_weeks - 1,
         f"A league starting in week {s.start_week} needs at least 2 regular-season weeks "
         f"(the regular season ends in week {s.regular_season_weeks})."),
        (s.start_week == 1 or s.trade_deadline_week >= s.start_week,
         f"The trade deadline (week {s.trade_deadline_week}) can't be before the first week ({s.start_week})."),
        (s.sim_from is None or s.sim_from >= 1, "The first simulated week can't be before week 1."),
        (s.mode in MODES, f"Unknown league mode '{s.mode}'. Valid: {list(MODES)}"),
        (ROOKIE_ROUNDS_RANGE[0] <= s.rookie_rounds <= ROOKIE_ROUNDS_RANGE[1],
         f"A rookie draft has {ROOKIE_ROUNDS_RANGE[0]} to {ROOKIE_ROUNDS_RANGE[1]} rounds."),
        (s.rookie_order in ROOKIE_ORDERS, f"Unknown rookie draft order '{s.rookie_order}'. Valid: {list(ROOKIE_ORDERS)}"),
        (KEEPERS_RANGE[0] <= s.keepers <= KEEPERS_RANGE[1],
         f"A team keeps {KEEPERS_RANGE[0]} to {KEEPERS_RANGE[1]} players."),
        (s.keeper_cost in KEEPER_COSTS, f"Unknown keeper cost '{s.keeper_cost}'. Valid: {list(KEEPER_COSTS)}"),
        (IR_SLOTS_RANGE[0] <= s.ir_slots <= IR_SLOTS_RANGE[1],
         f"A team has {IR_SLOTS_RANGE[0]} to {IR_SLOTS_RANGE[1]} IR spots."),
        (TAXI_RANGE[0] <= s.taxi <= TAXI_RANGE[1], f"A taxi squad has {TAXI_RANGE[0]} to {TAXI_RANGE[1]} spots."),
        (s.taxi == 0 or s.mode == "dynasty", "Only a dynasty league has a taxi squad."),
    )
    for passed, message in checks:
        if not passed:
            raise ValueError(message)


@dataclass(frozen=True)
class Team(_Record):
    id: int                                   # 1..N = the round-1 draft slot; the user's is settings.draft_slot
    name: str
    is_user: bool
    roster: tuple[int, ...]
    chaos: float                              # how far a CPU strays from ADP
    lean: Mapping[str, float] = field(hash=False)      # position -> multiplier on a CPU's draft score
    ir: tuple[int, ...] = ()                  # players in the IR slot (not in `roster`); see replay_ir
    persona: str = "balanced"                # a CPU's trading style (replay_personas.PERSONAS)
    hype: float = 1.0                         # a CPU's multiple on opportunity shocks (replay_personas.hype_for); old saves: calm
    fan_of: str | None = None                 # a "fan" CPU's favourite NFL team (replay_fans); None otherwise and in old saves
    taxi: tuple[int, ...] = ()                # taxi squad (not in `roster`: never starts, not counted against
                                              # roster_size or position limits); see replay_taxi; old saves: none


@dataclass(frozen=True)
class Pick(_Record):
    overall: int
    round: int
    team_id: int
    player_id: int


@dataclass(frozen=True)
class WeekResult(_Record):
    week: int
    matchups: Matchups
    scores: Mapping[int, float] = field(hash=False)                              # team id -> points
    starters: Mapping[int, Mapping[str, tuple[int, ...]]] = field(hash=False)    # team id -> slot -> players
    points: Mapping[int, float] = field(hash=False)        # player id -> real points, every team's starters only
    playoff: bool = False
    bench: Mapping[int, tuple[int, ...]] = field(default_factory=lambda: MappingProxyType({}), hash=False)  # {} = not saved


@dataclass(frozen=True)
class Claim(_Record):
    id: int
    team_id: int
    add: int
    drop: int | None
    bid: int = 0                              # whole dollars; always 0 outside FAAB


@dataclass(frozen=True)
class Offer(_Record):                         # every executed trade (CPU-CPU too) and CPU offer to the user is kept
    id: int
    week: int
    from_team: int
    to_team: int
    give: tuple[int, ...]                     # what from_team sends
    get: tuple[int, ...]
    status: str                               # "pending" | "accepted" | "declined" | "expired" | "countered"
    counter_to: int | None = None             # the Offer id this one answers with a counter
    message: str = ""                         # a CPU's one line to the user about it (replay_chat); "" = none
    kind: str = ""                            # a CPU offer to the user: "want" (for his player, at its edge; a
                                              # haggler's opening lowball), "shop", "counter" (to his declined
                                              # proposal), "haggle" (a haggler's counter) or "rebuild" (a dynasty
                                              # veteran-for-picks deal, replay_rebuild); "" = saved before kinds
    reply: str | None = None                  # the CPU's one line when it turned the user's proposal down
                                              # (replay_chat_offers.decline_reply); None = none, and in old saves


@dataclass(frozen=True)
class Event(_Record):
    id: int
    week: int
    kind: str          # "draft" | "add" | "drop" | "claim" | "ir" | "trade" | "result" | "playoffs" | "champion" | "taxi"
    team_id: int | None
    text: str
    player_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class Shop(_Record):                          # a worried CPU shopping one of his players to the user (replay_mood)
    team_id: int
    player_id: int
    week: int                                 # the week it is open for; renewed while he stays worried
    discount: float                           # share off his usual price for the user (0.05-0.15); never shown
    opened: int = 0                           # the week it opened (kept on renewal); old saves: 0 (from the start)


@dataclass(frozen=True)
class Chat(_Record):                          # one line in the league chat (replay_chat); the text is kept as posted
    id: int
    week: int
    team_id: int
    to_team: int | None                       # None: to the league; else addressed to that team
    kind: str
    text: str
    player_ids: tuple[int, ...] = ()
    line: int = -1                            # its index in the bank bucket, so a game uses each line once a round


@dataclass(frozen=True)
class Standing(_Record):                      # one team's line in a finished season (replay_offseason.summary)
    team_id: int
    place: int                                # final place, 1 = champion
    wins: int
    losses: int
    ties: int
    points_for: float


@dataclass(frozen=True)
class SeasonSummary(_Record):                 # a finished season of a dynasty or keeper league
    season: int
    champion: int | None
    standings: tuple[Standing, ...]           # by place


@dataclass(frozen=True)
class State(_Record):
    phase: str                                # "draft" | "waivers" | "open" | "complete", and between seasons of a
                                              # dynasty or keeper league "keepers" (choosing) or "cutdown" (the user
                                              # is over the roster limit after the rookie draft)
    week: int                                 # the next (real NFL) week to be played; draft_week() during the draft
    teams: tuple[Team, ...]
    draft_order: tuple[int, ...]              # team ids in round-1 order (snake reverses on even rounds)
    picks: tuple[Pick, ...]
    schedule: tuple[Matchups, ...]            # regular season, index 0 = settings.start_week (week 1 in most leagues)
    results: tuple[WeekResult, ...]
    waiver_order: tuple[int, ...]             # rolling priority, first = next claim wins
    claims: tuple[Claim, ...]                 # the user's pending claims, in preference order
    locked: tuple[int, ...]                   # dropped players: on waivers until the next start of week
    lineup: Mapping[str, tuple[int, ...]] | None = field(hash=False)     # the user's manual starters; None = auto
    offers: tuple[Offer, ...]
    events: tuple[Event, ...]
    traded: Mapping[int, int] = field(hash=False)          # player id -> week he was last traded
    champion: int | None = None
    next_id: int = 1                          # the next Claim / Offer / Event id
    faab_spent: Mapping[int, int] = field(default_factory=dict, hash=False)   # team id -> FAAB dollars spent
    counter_searched: Mapping[int, int] = field(default_factory=dict, hash=False)  # CPU id -> week it last looked
    shops: tuple[Shop, ...] = ()              # players CPUs are shopping to the user (replay_mood); old saves: none
    chat: tuple[Chat, ...] = ()               # the league chat, oldest first (replay_chat); old saves: empty
    draft_kind: str = "startup"               # the draft running or last held: "startup" | "rookie" | "keeper"
    slots: tuple[tuple[int, int], ...] = ()   # every pick of the current draft as (round, team id); () = the
                                              # snake over settings.rounds (a startup draft, old saves)
    history: tuple[SeasonSummary, ...] = ()   # finished seasons, oldest first (dynasty and keeper leagues)
    draft_round: Mapping[int, int] = field(default_factory=dict, hash=False)   # keeper leagues: player -> the round
                                              # he was last drafted or kept in; none = a pickup (the last round)
    carried: tuple[tuple[int, str, str], ...] = ()   # (id, name, position) of held players this season's pool lacked
                                              # at the rollover (replay_offseason.with_carried puts them back)
    kept: tuple[int, ...] = ()                # keeper leagues: the players kept into this season (each further year
                                              # kept costs a round earlier)
    pick_owners: Mapping[str, int] = field(default_factory=dict, hash=False)  # dynasty: "{season}:{round}:{team}" ->
                                              # the rookie pick's owner now, only picks that moved (replay_picks)


# ---------------- JSON ----------------

def _encode(value):
    if is_dataclass(value) and not isinstance(value, type):
        return {spec.name: _encode(getattr(value, spec.name)) for spec in fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _encode(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_encode(item) for item in value]
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, Integral):           # numpy ints included
        return int(value)
    if isinstance(value, Real):
        return float(value)
    raise TypeError(f"Can't store a {type(value).__name__} in replay state.")


def to_json(obj) -> str:
    """Compact JSON for a Settings or State (which carries "v": STATE_VERSION). NaN and infinity: ValueError."""
    payload = {"v": STATE_VERSION, **_encode(obj)} if isinstance(obj, State) else _encode(obj)
    return json.dumps(payload, separators=(",", ":"), allow_nan=False)


_hints = lru_cache(maxsize=None)(typing.get_type_hints)


def _decode(kind, value):
    """Rebuild `value` (parsed JSON) as the annotated type `kind`."""
    if value is None:
        return None
    origin, args = typing.get_origin(kind), typing.get_args(kind)
    if origin in (typing.Union, types.UnionType):
        return _decode(next(arg for arg in args if arg is not type(None)), value)
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_decode(args[0], item) for item in value)
        return tuple(_decode(arg, item) for arg, item in zip(args, value, strict=True))
    if origin is not None and issubclass(origin, Mapping):
        key_kind, item_kind = args
        return {key_kind(key): _decode(item_kind, item) for key, item in value.items()}
    if is_dataclass(kind):
        hints = _hints(kind)
        return kind(**{spec.name: _decode(hints[spec.name], value[spec.name])
                       for spec in fields(kind) if spec.name in value})      # a missing key keeps its default
    return kind(value)


def _from_json(kind: type, text: str, version: int | None = None):
    try:
        saved = json.loads(text)
        found = saved.get("v") if version is not None else None
        if found == version:
            return _decode(kind, saved)
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Not a valid replay {kind.__name__.lower()}: {type(exc).__name__}") from exc
    raise ValueError(f"This replay league was saved in format version {found}; this app reads version {version}.")


def settings_from_json(text: str) -> Settings:
    return _from_json(Settings, text)


def state_from_json(text: str) -> State:
    return _from_json(State, text, STATE_VERSION)


# ---------------- randomness ----------------

def _word(value: int | str) -> int:
    """A stable 32-bit word for one seed part (Python's own hash() is salted per process)."""
    if isinstance(value, bool) or not isinstance(value, (str, Integral)):
        raise ValueError(f"Random streams are named by ints and strings, not {type(value).__name__}.")
    return zlib.crc32((f"s:{value}" if isinstance(value, str) else f"i:{int(value)}").encode())


def season_seed(seed: int, settings: Settings, state: State) -> int:
    """The seed a season of the league plays on: the game's own for its first season (every redraft league), a
    stable draw from it for each later one, so a dynasty's schedules and draws differ from year to year."""
    first = state.history[0].season if state.history else settings.season
    if settings.season == first:
        return seed
    return int(rng(seed, "season", settings.season - first).integers(2 ** 31 - 1))


def rng(seed: int, *stream: int | str) -> np.random.Generator:
    """The generator for one decision, e.g. rng(seed, "draft", pick): same inputs, same numbers, in any process."""
    return np.random.default_rng([_word(part) for part in (seed, *stream)])


# ---------------- reading and updating a state ----------------

def team(state: State, team_id: int) -> Team:
    found = next((t for t in state.teams if t.id == team_id), None)
    if found is None:
        raise ValueError(f"No team {team_id} in this league.")
    return found


def user_team(state: State) -> Team:
    found = next((t for t in state.teams if t.is_user), None)
    if found is None:
        raise ValueError("This league has no user team.")
    return found


def held(team: Team) -> tuple[int, ...]:
    """Everyone the team owns: its active roster, then its IR, then its taxi squad. Walk a team's players
    through this."""
    return (*team.roster, *team.ir, *team.taxi)


def counted(team: Team) -> tuple[int, ...]:
    """Its active roster and IR: what its lineup solves and position limits see (never the taxi squad, who
    can't start)."""
    return (*team.roster, *team.ir)


def rostered(state: State) -> frozenset[int]:
    return frozenset(pid for t in state.teams for pid in held(t))


def with_team(state: State, team: Team) -> State:
    """The state with that team replaced (matched by id); a shop whose player left its active roster closes."""
    if all(t.id != team.id for t in state.teams):
        raise ValueError(f"No team {team.id} in this league.")
    shops = tuple(shop for shop in state.shops if shop.team_id != team.id or shop.player_id in team.roster)
    return replace(state, teams=tuple(team if t.id == team.id else t for t in state.teams), shops=shops)


_DOUBLE_STOP = re.compile(r"(?<!\.)\.\.(?!\.)")


def tidy(text: str) -> str:
    """One full stop where a sentence ends on a name that has one ("Deebo Samuel Sr.."); an ellipsis stays."""
    return _DOUBLE_STOP.sub(".", text)


def add_event(state: State, kind: str, team_id: int | None, text: str, player_ids: Sequence[int] = ()) -> State:
    event = Event(id=state.next_id, week=state.week, kind=kind, team_id=team_id, text=tidy(text),
                  player_ids=tuple(player_ids))
    return replace(state, events=(*state.events, event), next_id=state.next_id + 1)


def rookie_draft(state: State) -> bool:
    """Is a dynasty league's rookie draft running (the offseason's trade window: replay_trades.TRADE_PHASES)?"""
    return state.phase == "draft" and state.draft_kind == "rookie"


def trades_open(state: State, settings: Settings) -> bool:
    """Can trades be made now? Through the deadline week, plus the waiver phase right after its games
    (week = deadline + 1, phase "waivers"); with no waivers it closes once the deadline week is played."""
    deadline = settings.trade_deadline_week
    return state.week <= deadline or (state.week == deadline + 1 and state.phase == "waivers"
                                      and settings.waiver_mode != "none")


def markdowns(state: State, team_id: int) -> dict[int, float]:
    """{player id: discount} for the players this CPU is shopping to the user this week (on his active roster)."""
    owner = team(state, team_id)
    return {shop.player_id: shop.discount for shop in state.shops
            if shop.team_id == team_id and shop.week == state.week and shop.player_id in owner.roster}


def expire_offers(state: State, player_ids: Iterable[int]) -> State:
    """Every pending offer naming one of these players marked "expired": he has left his team (traded or dropped),
    so the deal can no longer happen as offered."""
    moved = set(player_ids)
    return replace(state, offers=tuple(replace(o, status="expired") if o.status == "pending" and moved & {*o.give, *o.get}
                                       else o for o in state.offers))


def pickups(state: State) -> frozenset[int]:
    """Players their team added or claimed this week and still has (from the log: an "add" or "claim" event names
    the added player first; a failed claim names a player the team doesn't hold). Just acquired."""
    found = set()
    for event in reversed(state.events):
        if event.week < state.week:
            break                                     # the log runs oldest first
        if (event.kind in ("add", "claim") and event.week == state.week and event.player_ids and event.team_id
                and event.player_ids[0] in held(team(state, event.team_id))):
            found.add(event.player_ids[0])
    return frozenset(found)


def faab_left(state: State, team_id: int) -> int:
    return FAAB_BUDGET - state.faab_spent.get(team_id, 0)


def trades_this_week(state: State, team_id: int) -> int:
    """Accepted Offers made this week with the team on either side (a CPU may make MAX_TRADES_PER_WEEK)."""
    return sum(o.status == "accepted" and o.week == state.week and team_id in (o.from_team, o.to_team)
               for o in state.offers)


def retrade_locked(state: State, player_id: int) -> bool:
    """He was traded less than RETRADE_LOCK_WEEKS weeks ago, so he can't be traded again yet."""
    return player_id in state.traded and state.week - state.traded[player_id] < RETRADE_LOCK_WEEKS


def release(state: State, settings: Settings, team_id: int, player_id: int, name: str | None = None,
            log: bool = True) -> State:
    """THE way a player leaves a roster without a trade partner: off the roster, onto waivers (`state.locked`,
    in both waiver modes) until the next start of week, with a "drop" event (`name` is for its text only).
    log=False skips the event, for a caller that logs one event for the whole move (add or claim)."""
    owner = team(state, team_id)
    if player_id not in held(owner):
        raise ValueError(f"{owner.name} can't drop a player who isn't on the roster.")
    smaller = replace(owner, roster=tuple(pid for pid in owner.roster if pid != player_id),
                      ir=tuple(pid for pid in owner.ir if pid != player_id),
                      taxi=tuple(pid for pid in owner.taxi if pid != player_id))
    dropped = expire_offers(replace(with_team(state, smaller), locked=(*(p for p in state.locked if p != player_id),
                                                                       player_id)), (player_id,))
    if player_id in state.draft_round:          # a keeper league: whoever picks him up keeps him at the last round
        dropped = replace(dropped, draft_round={k: v for k, v in state.draft_round.items() if k != player_id})
    if not log:
        return dropped
    return add_event(dropped, "drop", team_id, f"{owner.name} dropped {name or 'a player'}", (player_id,))


def _round(order: Sequence[int], turn: int, flip: int) -> Matchups:
    """One round of the circle method: order[0] stays, the rest rotate; home and away alternate."""
    rest = order[1:]
    circle = [order[0], *rest[turn:], *rest[:turn]]
    pairs = [(circle[i], circle[-1 - i]) for i in range(len(circle) // 2)]
    return tuple(pair if (i + turn + flip) % 2 else pair[::-1] for i, pair in enumerate(pairs))


def round_robin(team_ids: Sequence[int], weeks: int, seed: int) -> tuple[Matchups, ...]:
    """A regular season: every team plays exactly once a week and any two teams meet as evenly as the weeks
    allow (their counts never differ by more than one). The same seed gives the same schedule."""
    ids = [int(team_id) for team_id in team_ids]
    if len(ids) < 2 or len(ids) % 2 or len(set(ids)) != len(ids) or weeks < 1:
        raise ValueError("A schedule needs an even number of different teams and at least one week.")
    shuffle = rng(seed, "schedule")
    order = [ids[i] for i in shuffle.permutation(len(ids))]
    turns = [int(turn) for turn in shuffle.permutation(len(ids) - 1)]       # the order the rounds are played in
    return tuple(_round(order, turns[week % len(turns)], week // len(turns)) for week in range(weeks))


def streak(state: State, team_id: int) -> int:
    """+n for n straight wins, -n for n straight losses, ending with the latest result (a tie ends it)."""
    run = 0
    for result in reversed(state.results):
        pair = next((p for p in result.matchups if team_id in p), None)
        if pair is None:
            continue
        other = pair[0] if pair[1] == team_id else pair[1]
        mine, theirs = result.scores[team_id], result.scores[other]
        step = 1 if mine > theirs else -1 if mine < theirs else 0
        if step == 0 or (run and (run > 0) != (step > 0)):
            break
        run += step
    return run


def losses_in_a_row(state: State, team_id: int) -> int:
    return max(0, -streak(state, team_id))


def standings(state: State) -> list[dict]:
    """Regular-season table, best first (playoff seeds): wins (a tie = half), points for, the lower team id."""
    rows = {t.id: {"team_id": t.id, "name": t.name, "wins": 0, "losses": 0, "ties": 0,
                   "points_for": 0.0, "points_against": 0.0} for t in state.teams}
    for result in (r for r in state.results if not r.playoff):
        for home, away in result.matchups:
            for mine, theirs in ((home, away), (away, home)):
                scored, allowed = result.scores.get(mine, 0.0), result.scores.get(theirs, 0.0)
                row = rows[mine]
                row["points_for"] += scored
                row["points_against"] += allowed
                row["wins" if scored > allowed else "losses" if scored < allowed else "ties"] += 1
    ordered = sorted(rows.values(), key=lambda r: (-(r["wins"] + 0.5 * r["ties"]), -r["points_for"], r["team_id"]))
    return [{**row, "points_for": round(row["points_for"], 2), "points_against": round(row["points_against"], 2),
             "rank": rank} for rank, row in enumerate(ordered, start=1)]


# ---------------- store (the only database code here) ----------------

class ReplayNotFound(LookupError):
    pass


def create(session: Session, name: str, settings: Settings, state: State, seed: int,
           commit: bool = True) -> ReplayLeague:
    """commit=False: only flushed (the row has its id), for a caller that adds more to the same transaction."""
    row = ReplayLeague(name=name, season=settings.season, seed=seed, settings=to_json(settings), state=to_json(state))
    session.add(row)
    session.commit() if commit else session.flush()
    return row


def _row(session: Session, league_id: int) -> ReplayLeague:
    row = session.get(ReplayLeague, league_id)
    if row is None:
        raise ReplayNotFound(f"No replay league {league_id}.")
    return row


def load(session: Session, league_id: int) -> tuple[ReplayLeague, Settings, State]:
    row = _row(session, league_id)
    return row, settings_from_json(row.settings), state_from_json(row.state)


def save(session: Session, row: ReplayLeague, state: State, settings: Settings | None = None) -> None:
    """Commit the new state; `settings` too when they changed (a live league's refresh moves sim_from)."""
    row.state = to_json(state)
    if settings is not None:
        row.settings = to_json(settings)
    row.updated_at = utc_now()
    session.commit()


def list_leagues(session: Session) -> list[ReplayLeague]:
    """Saved games, most recently played first."""
    return list(session.scalars(select(ReplayLeague).order_by(ReplayLeague.updated_at.desc(), ReplayLeague.id.desc())))


def delete(session: Session, league_id: int) -> None:
    row = _row(session, league_id)
    session.execute(sql_delete(ReplaySeasonData).where(ReplaySeasonData.league_id == league_id))  # a simulated season
    session.delete(row)
    session.commit()
