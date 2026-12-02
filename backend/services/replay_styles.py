"""Replay League: what a CPU's trading style makes of one deal, beyond `replay_personas.private_value`.

`mind_for` reads the state once per side of a deal and returns a `Mind`; `price` is then what that CPU thinks a
player is worth in it (replay_trade_value.tally uses it for both sides):

- pricing persona: a tilted manager on a skid prices like panicky (`replay_personas.pricing_persona`).
- fan: his favourite team's players FAN_BONUS more (his own and the ones he trades for).
- outlook (`outlook`, replay_outlook): "contend", "rebuild" or "hold". Outside dynasty leagues it is the plain read,
  in a playoff spot or out of one from league week CONTEND_FROM; a dynasty league reads the race's odds, last
  season's finish and the roster's age with hysteresis. `contending`, `rebuilding` and `in_spot` read it.
- contender: while he contends (`contending`), a player who would
  start for him this week (his best lineup before the deal for what he sends, after it for what he gets)
  counts CONTEND_START more, anyone else (bench depth, out players) CONTEND_BENCH less. A rookie draft pick
  (dynasty, `pick_price`) is no help this season: it counts CONTEND_BENCH less to him then, and CONTEND_START more
  once he rebuilds (`rebuilding`): contenders give picks, rebuilders ask for them.
- a dynasty CPU's outlook on its prices (`Mind.outlook`, every persona): a rebuilder marks a player by AGE_LEAN of the
  market's age multiple past 1 (`age_factor`: an old one down, a young one up, at most AGE_CAP) and picks PICK_LEAN up,
  a contender the reverse (a contender persona keeps its own pick terms instead); a rebuilder also feels a lineup
  loss at replay_trade_value.REBUILD_LOSS_WEIGHT.
- spent (`spent`, a dynasty league): an old player (age multiple below 1) the news has out for the season is worth
  nothing to a CPU that would receive him: his dynasty chart keeps his later seasons, but those are his worst, and
  nobody trading for this season gets anything from him now (2021 QA: a contender gave Jakobi Meyers and two picks for
  James White, out for the season, and cut him in the offseason). A one-season league's chart already prices him near
  0. What a contender pays up for (its starters, a need, its outlook) never reaches an out player: none of them starts.
- feelings (replay_mood.feeling, on his own players): worried caps his price at the chart, and "high on"
  (`markup`) asks ATTACH_LOW over max(price, chart) at the threshold, rising to ATTACH_HIGH at ATTACH_STRONG,
  whoever buys. So a feeling and his price always point the same way, whatever the style adds.
- needs and deep (`position_needs`): for each position with starting slots of its own (QB, RB, WR, TE; n of
  them, a SUPERFLEX counting as a QB slot: superflex leagues start two QBs; a FLEX belongs to no one position,
  so it counts for none), a team's weakest starter there is its n-th best healthy player's chart and the
  league bar the median of every team's. It needs P when its weakest starter is below NEED_SHARE x the bar (or
  it has fewer than n healthy), and is deep at P when n + 1 or more of its healthy players there are at or
  above the bar. A CPU pays NEED_BONUS (NEED_DEEP_BONUS when everything it sends is from positions where it is
  deep) on the net gain at a position it needs: what it gets there that would START for it after the deal
  (`Mind.filling`), less what it sends at that position. So swapping one back for another earns nothing. That
  and its lineup gain together add at most NEED_CAP of what it gives (`tally`).
All numbers are the user's choices, inside the brief's ranges. Pure: the state and a Knowledge in, numbers out.
"""
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache

from types import MappingProxyType

from services import (replay_dynasty_age, replay_fans, replay_hold, replay_mood, replay_outlook, replay_personas,
                      replay_pool, replay_slots)
from services import replay_values as rv
from services.replay_state import Settings, State, Team
from services.replay_values import Knowledge

FAN_BONUS = 0.10                # "about 10% higher"
CONTEND_FROM = replay_outlook.CONTEND_FROM
CONTEND_START = 0.09            # "about 8-10% more"
CONTEND_BENCH = 0.10            # "about 10% less"
ATTACH_LOW, ATTACH_HIGH = 0.08, 0.15
ATTACH_STRONG = 3 * replay_mood.HIGH    # a feeling this strong (0.24) asks the full ATTACH_HIGH
NEED_SHARE = 0.5                # a weakest starter below half the league's median one is a weak spot
NEED_BONUS, NEED_DEEP_BONUS, NEED_CAP = 0.05, 0.10, 0.10
NEED_POSITIONS = ("QB", "RB", "WR", "TE")
# A dynasty CPU's outlook (replay_outlook) on its prices: a rebuilder marks a player by AGE_LEAN of the dynasty
# market's own age multiple past it (an old one down, a young one up), a contender the other way, at most AGE_CAP
# either way; picks PICK_LEAN up for a rebuilder and down for a contender. Hand-set, bounded by the two-CPU chains
# (tests/test_replay_rebuild_chains.py): a veteran bought from a rebuilder and sold to a contender, or a pick the
# other way, must leave the user no more ahead than one CPU's round-trip ceiling.
AGE_LEAN, AGE_CAP = 0.25, 0.02
PICK_LEAN = 0.02


@dataclass(frozen=True)
class Mind:
    """One CPU's view of one deal."""
    persona: str                         # his style (Team.persona)
    pricing: str                         # the persona his prices follow now
    hype: float = 1.0
    fan_of: str | None = None
    contending: bool = False
    starting: frozenset[int] = frozenset()      # who would start for him (contender only)
    needs: frozenset[str] = frozenset()
    deep: frozenset[str] = frozenset()
    filling: frozenset[int] = frozenset()       # what it gets that would start at a position it needs
    rebuilding: bool = False                    # a contender out of a playoff spot (`pick_price`)
    outlook: str = replay_outlook.HOLD          # dynasty leagues only: its outlook, on its prices (`age_factor`)


def plain(persona: str, hype: float = 1.0) -> Mind:
    """A Mind with no state: the persona's private values only."""
    return Mind(persona, persona, hype)


def outlook(state: State, settings: Settings, know: Knowledge | None, team_id: int) -> str:
    """"rebuild" | "contend" | "hold": what the team thinks of its season now (replay_outlook)."""
    return replay_outlook.outlooks(state, settings, know)[team_id]


def contending(state: State, settings: Settings, team_id: int, know: Knowledge | None = None) -> bool:
    """Is he contending? Outside dynasty leagues: in a playoff spot, from league week CONTEND_FROM on."""
    return outlook(state, settings, know, team_id) == replay_outlook.CONTEND


def rebuilding(state: State, settings: Settings, team_id: int, know: Knowledge | None = None) -> bool:
    """Is he rebuilding? Outside dynasty leagues: out of a playoff spot, from league week CONTEND_FROM on."""
    return outlook(state, settings, know, team_id) == replay_outlook.REBUILD


def in_spot(state: State, settings: Settings, team_id: int, know: Knowledge | None = None) -> bool:
    """Is he in a playoff spot (contending, in a dynasty league), from league week CONTEND_FROM on? Before it nobody
    is in or out; during a rookie draft the race is last season's."""
    return contending(state, settings, team_id, know)


def _healthy(know: Knowledge, roster: Sequence[int], position: str) -> list[float]:
    return sorted((know.by_id[pid].chart for pid in roster if pid in know.by_id
                   and know.by_id[pid].position == position and not know.by_id[pid].out), reverse=True)


Needs = Mapping[int, tuple[frozenset[str], frozenset[str]]]


def position_needs(state: State, settings: Settings, know: Knowledge) -> Needs:
    """{team id: (positions it needs, positions where it is deep)} for every team, from its active roster.
    Cached (read-only): a trade search asks again for every deal it scores on the same rosters."""
    return _needs(know, tuple((team.id, team.roster) for team in state.teams), tuple(settings.starters.items()))


@lru_cache(maxsize=8)       # few: an entry keeps its Knowledge alive (hashed by identity, so never stale)
def _needs(know: Knowledge, rosters: tuple[tuple[int, tuple[int, ...]], ...],
           starters: tuple[tuple[str, int], ...]) -> Needs:
    found: dict[int, tuple[set[str], set[str]]] = {team_id: (set(), set()) for team_id, _ in rosters}
    for position in NEED_POSITIONS:
        slots = replay_slots.own_slots(position, dict(starters))
        if slots <= 0:
            continue
        charts = {team_id: _healthy(know, roster, position) for team_id, roster in rosters}
        weakest = {tid: (c[slots - 1] if len(c) >= slots else 0.0) for tid, c in charts.items()}
        bar = statistics.median(weakest.values())
        for tid, held in charts.items():
            if weakest[tid] < NEED_SHARE * bar or len(held) < slots:
                found[tid][0].add(position)
            elif bar > 0 and sum(chart >= bar for chart in held) >= slots + 1:
                found[tid][1].add(position)
    return MappingProxyType({tid: (frozenset(needs), frozenset(deep)) for tid, (needs, deep) in found.items()})


def clear_cache() -> None:
    _needs.cache_clear()


replay_pool.CLEAR_HOOKS.append(clear_cache)


def mind_for(state: State, settings: Settings, know: Knowledge, team: Team, sends: Sequence[int] = (),
             kept: Sequence[int] = (), needs: Needs | None = None) -> Mind:
    """The CPU's Mind for sending `sends` and keeping `kept` of what it gets (`needs`: position_needs, if known)."""
    needed, deep = (needs if needs is not None else position_needs(state, settings, know))[team.id]
    look = outlook(state, settings, know, team.id) if settings.mode == "dynasty" else replay_outlook.HOLD
    mind = Mind(team.persona, replay_personas.now(state, team), team.hype, team.fan_of, needs=needed, deep=deep,
                outlook=look)
    contends = team.persona == "contender" and contending(state, settings, team.id, know)
    if team.persona == "contender" and not contends and rebuilding(state, settings, team.id, know):
        mind = replace(mind, rebuilding=True)
    wanted = [pid for pid in kept if know.by_id[pid].position in needed]
    if not contends and not wanted:
        return mind
    after = rv.starters(know, [pid for pid in team.roster if pid not in sends] + list(kept), settings)
    mind = replace(mind, filling=frozenset(pid for pid in wanted if pid in after))
    if not contends:
        return mind
    starting = (rv.starters(know, team.roster, settings) & set(sends)) | (after & set(kept))
    return replace(mind, contending=True, starting=frozenset(starting))


def markup(know: Knowledge, mind: Mind, player_id: int) -> float:
    """The share he asks over his price for his own player he is high on (0 without the feeling)."""
    felt = replay_mood.feeling(know.by_id[player_id], mind.pricing, mind.hype)
    if felt is None or felt.kind != "high":
        return 0.0
    reach = min(1.0, max(0.0, (felt.strength - replay_mood.HIGH) / (ATTACH_STRONG - replay_mood.HIGH)))
    return ATTACH_LOW + (ATTACH_HIGH - ATTACH_LOW) * reach


def price(know: Knowledge, mind: Mind, player_id: int, own: bool = False, attach: bool = True) -> float:
    """What he thinks the player is worth in this deal. `own`: one of his, where his feelings apply (`attach`
    False leaves out the "high on" mark-up, to tell whether it alone sank a deal)."""
    value = know.by_id[player_id]
    if not own and spent(know, player_id):
        return 0.0
    worth = replay_personas.private_value(value, mind.pricing, mind.hype)
    ours = replay_fans.is_club(mind.fan_of, value.team)       # a fan's own team: the bonus, and never worried
    if ours:
        worth *= 1 + FAN_BONUS
    if mind.contending:
        worth *= 1 + CONTEND_START if player_id in mind.starting else 1 - CONTEND_BENCH
    if mind.outlook != replay_outlook.HOLD:             # the hot loop: most minds hold
        worth *= age_factor(know, mind, player_id)
    if not own:
        return worth
    felt = replay_mood.feeling(value, mind.pricing, mind.hype)
    if felt is not None and felt.kind == "worried" and not ours:
        return min(worth, value.chart)
    if felt is not None and felt.kind == "high":
        return max(worth, value.chart) * (1 + (markup(know, mind, player_id) if attach else 0.0))
    return worth


def spent(know: Knowledge, player_id: int) -> bool:
    """A dynasty league's old player (age multiple below 1) out for the season (module docstring; a duck-typed
    knowledge without `dynasty` is a one-season league)."""
    value = know.by_id[player_id]
    return (getattr(know, "dynasty", False) and player_id in know.age and replay_hold.season_over(value)
            and replay_dynasty_age.multiplier(value.position, know.age[player_id]) < 1)


def age_factor(know: Knowledge, mind: Mind, player_id: int) -> float:
    """His outlook's multiple on a player (1 when he holds or the age is unknown): see AGE_LEAN."""
    if mind.outlook == replay_outlook.HOLD or player_id not in know.age:
        return 1.0
    value = know.by_id[player_id]
    tilt = min(AGE_CAP, max(-AGE_CAP, AGE_LEAN * (replay_dynasty_age.multiplier(value.position, know.age[player_id]) - 1)))
    return 1 + tilt if mind.outlook == replay_outlook.REBUILD else 1 - tilt


def pick_price(mind: Mind, chart: float) -> float:
    """What he thinks a rookie draft pick worth `chart` on the trade chart is worth (module docstring): a contender's
    own terms, else his outlook's PICK_LEAN (never both: stacked, a rebuilding contender's +12% let the user pay him
    in picks and resell the veteran at a profit)."""
    if mind.contending:
        return chart * (1 - CONTEND_BENCH)
    if mind.rebuilding:
        return chart * (1 + CONTEND_START)
    return chart * {replay_outlook.REBUILD: 1 + PICK_LEAN, replay_outlook.CONTEND: 1 - PICK_LEAN}.get(mind.outlook, 1.0)


def need_bonus(know: Knowledge, mind: Mind, sends: Sequence[int], kept_worth: Mapping[int, float],
               sent_worth: Mapping[int, float]) -> float:
    """NEED_BONUS (NEED_DEEP_BONUS when it pays only from positions where it is deep) of its net gain at the
    positions it needs: what it gets there that would start (`Mind.filling`) less what it sends there. Before
    NEED_CAP."""
    positions = {know.by_id[pid].position for pid in mind.filling if pid in kept_worth}
    gain = sum(max(0.0, sum(kept_worth[pid] for pid in mind.filling if know.by_id[pid].position == position)
                   - sum(sent_worth[pid] for pid in sends if know.by_id[pid].position == position))
               for position in positions)
    if gain <= 0:
        return 0.0
    from_depth = bool(sends) and all(know.by_id[pid].position in mind.deep for pid in sends)
    return (NEED_DEEP_BONUS if from_depth else NEED_BONUS) * gain
