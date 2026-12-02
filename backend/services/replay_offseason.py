"""Replay League: between two seasons of a dynasty or keeper league. Pure: state in, state out.

    season complete -> (history gets `summary`) -> next-season route: `begin` on the new season as of week 0
      dynasty: phase "draft", kind "rookie" (linear, `draft_slots`) -> `after_draft`: CPUs cut down at once;
               the user over the limit -> phase "cutdown" (the drop action) -> `start_season`
      keeper:  phase "keepers" -> replay_keepers.choose_keepers -> phase "draft", kind "keeper" (the snake without
               each team's keeper rounds) -> `after_draft` -> `start_season`

A rollover starts a fresh season in the same State: results, schedule, picks, offers, claims, waivers, lineup,
events, chat, shops, trade locks, FAAB and the champion are reset; teams (rosters, personas, names) carry over, IR
players come back to the roster, and `next_id` keeps counting. A rostered player the new season's pool lacks (he
retired, or no list has him before week 1) stays on his team: `State.carried` names him and `with_carried` puts him
back into the league's season data with no ADP and a 0.0 week-1 projection, for every carried player alike, so
nothing about his future shows.

No hindsight: `begin` and everything after it read the new season as of week 0 only (`known`, or a Knowledge built
on it); the rookie pool comes from `experience`, a preseason fact. Redraft leagues never get here.
"""
from collections.abc import Sequence
from dataclasses import replace
from functools import lru_cache
from types import MappingProxyType

from services import (
    replay_bracket, replay_dynasty, replay_picks, replay_pool, replay_state as rs, replay_taxi, replay_values as rv,
)
from services.replay_keepers import choose_keepers, keeper_options, keeper_order  # noqa: F401 (re-exported)
from services.replay_pool import PoolPlayer, SeasonData
from services.replay_rookie_draft import rookie_pool  # noqa: F401 (re-exported)
from services.replay_state import SeasonSummary, Settings, Standing, State
from services.replay_values import Knowledge

MULTI_SEASON = ("dynasty", "keeper")


def not_played(season: int) -> str:
    """Why a league can't move on to `season`: there is no data, real or simulated, for it yet."""
    return f"The {season} season has not been played or simulated yet."
OFFSEASON_PHASES = ("keepers", "cutdown")


# ---------------- the season that ended ----------------

def summary(state: State, settings: Settings) -> SeasonSummary:
    """A complete season's line for `State.history`: champion and every team's final place and record."""
    rows = replay_bracket.final_standings(state, settings)
    return SeasonSummary(settings.season, state.champion, tuple(
        Standing(row["team_id"], row["place"], row["wins"], row["losses"], row["ties"], row["points_for"])
        for row in rows))


def next_settings(settings: Settings, season: int, sim_from: int | None) -> Settings:
    """The league on its next season: a league that jumped in mid-season plays full seasons afterwards; a live-only
    league stays one only on a live season (a future season has no real games to wait for)."""
    return replace(settings, season=season, start_week=1, sim_from=sim_from,
                   live_only=settings.live_only and sim_from is not None and sim_from > 1)


# ---------------- the rollover ----------------

def _carried(teams: Sequence[rs.Team], before: Sequence[tuple[int, str, str]], known: SeasonData,
             old: SeasonData) -> tuple[tuple[int, str, str], ...]:
    """(id, name, position) of every held player the new pool lacks, named as the old season knew him."""
    named = {pid: (name, position) for pid, name, position in before}
    found = []
    for team in teams:
        for pid in rs.held(team):
            if pid in known.players:
                continue
            player = old.players.get(pid)
            name, position = (player.name, player.position) if player else named[pid]
            found.append((pid, name, position))
    return tuple(sorted(found))


def _promote_stale(team: rs.Team, known: SeasonData) -> rs.Team:
    """A team's taxi players past their second season (or gone from the pool) back on its active roster, so nobody
    is blocked in the offseason (the cut-down after the rookie draft brings it to the limit). The user's too: no
    taxi move or drop is possible during the rookie draft, so a stale one would shut him out of its trades with no
    way to fix it. Taxi players otherwise stay."""
    stale = tuple(pid for pid in team.taxi
                  if known.experience.get(pid, replay_taxi.VETERAN) > replay_taxi.MAX_EXPERIENCE)
    return replace(team, roster=(*team.roster, *stale), taxi=tuple(pid for pid in team.taxi if pid not in stale))


def begin(state: State, settings: Settings, known: SeasonData, seed: int, *, old: SeasonData) -> State:
    """The rollover onto `settings.season` (`next_settings`). `known` is the NEW season as of week 0 (nothing later
    is read); `old` the season just finished, as the league held it (names of players the new pool lacks)."""
    if settings.mode not in MULTI_SEASON:
        raise ValueError("A redraft league ends with its season: start a new league to play another.")
    if state.phase != "complete":
        raise ValueError("Finish this season before starting the next one.")
    if not state.history or state.history[-1].season != settings.season - 1:
        raise ValueError(f"This league can't move on to the {settings.season} season.")
    teams = tuple(_promote_stale(replace(t, roster=(*t.roster, *t.ir), ir=()), known) for t in state.teams)
    fresh = replace(state, phase="draft", week=rs.draft_week(settings), teams=teams, picks=(), schedule=(),
                    results=(), claims=(), locked=(), lineup=None, offers=(), events=(), traded={}, champion=None,
                    faab_spent={}, counter_searched={}, shops=(), chat=(), slots=(),
                    carried=_carried(teams, state.carried, known, old))
    if settings.mode == "keeper":
        return replace(fresh, phase="keepers", draft_kind="keeper")
    slots = draft_slots(fresh, settings, seed)[:len(rookie_pool(fresh, known))]   # never more picks than rookies
    order = tuple(dict.fromkeys(team for _, team in slots)) or fresh.draft_order
    return replace(fresh, draft_kind="rookie", slots=slots, draft_order=order)


def _finish_order(state: State) -> list[int]:
    """Team ids worst first by last season's final places."""
    return [row.team_id for row in sorted(state.history[-1].standings, key=lambda row: -row.place)]


def _lottery(teams: list[int], draw) -> list[int]:
    """The non-playoff teams' order by a weighted draw without replacement: the worst team (first) has weight n,
    the next n - 1, ... the best 1, so the odds fall linearly; each pick draws among the teams still in it."""
    left, weights, order = list(teams), list(range(len(teams), 0, -1)), []
    while left:
        total = sum(weights)
        index = int(draw.choice(len(left), p=[w / total for w in weights]))
        order.append(left.pop(index))
        weights.pop(index)
    return order


def rookie_slots(state: State, settings: Settings, seed: int) -> tuple[tuple[int, int], ...]:
    """The linear rookie draft, the same order every round: the non-playoff teams worst first by their regular-season
    record (rs.standings' order reversed; the consolation games decide places, never picks, so nobody loses them to
    pick higher), or by `_lottery`, seeded per season; then the playoff teams by final place, the champion last.
    replay_pick_odds prices every pick on this order."""
    rows = state.history[-1].standings
    out = [row.team_id for row in sorted((row for row in rows if row.place > settings.playoff_teams),
                                         key=lambda row: (row.wins + 0.5 * row.ties, row.points_for, -row.team_id))]
    playoff = [team for team in _finish_order(state) if team not in out]
    if settings.rookie_order == "lottery":
        out = _lottery(out, rs.rng(seed, "lottery", settings.season))
    order = [*out, *playoff]
    return tuple((round_, team) for round_ in range(1, settings.rookie_rounds + 1) for team in order)


def draft_slots(state: State, settings: Settings, seed: int) -> tuple[tuple[int, int], ...]:
    """The rookie draft's picks as (round, ORIGINAL team): `rookie_slots`. Who makes each pick is read live from
    its owner (`replay_picks.slot_owner` via replay_draft), so a pick traded during the draft moves with it."""
    return rookie_slots(state, settings, seed)


# ---------------- after the draft ----------------

def _cut_order(team: rs.Team, settings: Settings, know: Knowledge) -> list[int]:
    """Who a CPU over the limit cuts, first to last: the lowest healthy chart first (a dynasty value: a star on
    preseason PUP is worth holding; then the chart, then the lowest id), never one whose loss leaves it unable to
    field a lineup."""
    roster = sorted(team.roster, key=lambda pid: (know.by_id[pid].healthy_chart, know.by_id[pid].chart, pid))
    cuts, kept = [], list(team.roster)
    for pid in roster:
        if len(kept) <= settings.roster_size:
            break
        rest = [p for p in kept if p != pid]
        if rv.can_field_lineup([know.by_id[p].position for p in rest], settings):
            cuts.append(pid)
            kept = rest
    return cuts


def cpu_cutdown(state: State, settings: Settings, know: Knowledge) -> State:
    """Every CPU over the roster limit cuts down to it at once (IR can't help: it opens in week 1)."""
    for team in state.teams:
        if not team.is_user:
            for pid in _cut_order(team, settings, know):
                state = rs.release(state, settings, team.id, pid, know.by_id[pid].name)
    return state


def over_limit(state: State, settings: Settings) -> int:
    """How many players the user must cut (0 when within the limit)."""
    return max(0, len(rs.user_team(state).roster) - settings.roster_size)


def start_season(state: State, settings: Settings, seed: int) -> State:
    """The new season's first week, as a startup draft's end starts one: its schedule (seeded per season), waiver
    priority worst first by last season's places, phase "open"."""
    weeks = settings.regular_season_weeks - settings.start_week + 1
    schedule = rs.round_robin(tuple(sorted(t.id for t in state.teams)), weeks, seed)
    return replace(state, schedule=schedule, waiver_order=tuple(_finish_order(state)), phase="open",
                   week=settings.start_week, slots=())


def after_draft(state: State, settings: Settings, know: Knowledge, seed: int) -> State:
    """A rookie or keeper draft is done: after a rookie draft its picks' owners are forgotten, the CPUs stash eligible
    players on open taxi spots (replay_taxi.cpu_taxi) and cut down, and a user over the limit cuts ("cutdown");
    otherwise the season starts (`start_season`)."""
    if state.draft_kind == "rookie":                  # its trade window closes: offers still pending lapse
        offers = tuple(replace(o, status="expired") if o.status == "pending" else o for o in state.offers)
        state = replay_picks.forget(replace(state, offers=offers), settings.season)
        state = replay_taxi.cpu_taxi(replace(state, phase="cutdown"), settings, know)
        state = cpu_cutdown(state, settings, know)
        if over_limit(state, settings):
            return replace(state, phase="cutdown")
    return start_season(state, settings, seed)


# ---------------- carried players ----------------

@lru_cache(maxsize=16)
def with_carried(data: SeasonData, carried: tuple[tuple[int, str, str], ...]) -> SeasonData:
    """`data` with every carried player in its pool (his own record when the season has one, else a bare one) and a
    0.0 week-1 projection when he has none: listed from the draft on, whether or not he plays later. Cached per
    season object and carried tuple, so caches keyed on the season object hit; `data` itself when none."""
    if not carried:
        return data
    players = dict(data.players)
    for pid, name, position in carried:
        players.setdefault(pid, PoolPlayer(pid, name, position))
    projected = {**{(pid, 1): 0.0 for pid, _, _ in carried}, **data.projected}
    found = replace(data, players=MappingProxyType(players), projected=MappingProxyType(projected))
    return replay_dynasty.follow(data, found, lambda raw: with_carried(raw, carried))     # a dynasty view stays one


replay_pool.EVICT_HOOKS.append(with_carried.cache_clear)
