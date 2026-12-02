"""Replay League: does a CPU think it should rebuild, contend or hold? (`outlooks`; read through replay_styles.)

Dynasty leagues read a real outlook, a pure function of what is public at `state.week`:
- The race: from league week CONTEND_FROM on, each team's odds of finishing on the right side of the playoff line,
  from the standings alone: its wins against the last team in (out) or the first team out (in), with half a game
  for holding the tiebreak, over the spread of two coin-flip records across the regular-season weeks left
  (GAME_VAR a week: each team wins half its games, so the difference of two records grows by 0.25 + 0.25 a week).
  A team one game out in week 5 has about 25%; three out in week 10 about 1%.
- The roster: its age lean, the mean of log(`replay_dynasty_age.multiplier`), weighted by one-season value, over
  the players it holds with a known age (below 0: its value sits in players the dynasty market marks down for age). The league's
  oldest third of rosters is "old", its youngest third "young"; with no ages on record every lean is 0 and nobody
  is either, so the record alone decides.
- Last season (`State.history`): during the offseason and the rookie draft, and until this season's race forms,
  the outlook is last season's finish (a playoff team contends; a young non-playoff team holds; an old one, or one
  in the bottom half of the non-playoff teams, rebuilds). It is also where this season's hysteresis starts.
Each week from CONTEND_FROM on steps the outlook (`_step`): contend at ENTER_CONTEND odds or better and keep it down to
LEAVE_CONTEND; rebuild below ENTER_REBUILD (OLD_ENTER_REBUILD for an old roster; a young roster never rebuilds, it
holds) and keep it up to that plus HYSTERESIS; else hold. The steps are replayed from the results each time, so
one result never flips a team back and forth and nothing is stored.
Other leagues keep the old binary read: from league week CONTEND_FROM (in a rookie draft, when there was a last
season) a team in a playoff spot contends and one out of it rebuilds.
"""
import math
import statistics
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from services import replay_dynasty_age, replay_pool, replay_state as rs
from services.replay_state import Settings, State, WeekResult

REBUILD, CONTEND, HOLD = "rebuild", "contend", "hold"
CONTEND_FROM = 4                # league week: three regular-season weeks played
GAME_VAR = 0.5                  # variance a week of the gap between two coin-flip records (0.25 + 0.25)
TIEBREAK = 0.5                  # games: holding the tiebreak (points for) is worth half a game
# Hand-set, deliberate exceptions: what odds a manager gives up or goes for it at is a choice about people, not
# football, and nothing in the data says it. The two hysteresis bands stop one result flipping him.
ENTER_CONTEND, LEAVE_CONTEND = 0.5, 0.35
ENTER_REBUILD, OLD_ENTER_REBUILD = 0.15, 0.20
HYSTERESIS = 0.15

_CACHE: OrderedDict = OrderedDict()
_CACHE_SIZE = 16
replay_pool.CLEAR_HOOKS.append(_CACHE.clear)


def outlooks(state: State, settings: Settings, know=None) -> Mapping[int, str]:
    """{team id: "rebuild" | "contend" | "hold"} for every team (the user's included), as known now. `know` (the
    week's Knowledge) supplies ages; None reads the record alone. Cached on the objects' identity: a trade
    search asks again for every deal it scores."""
    key = (id(state), id(settings), id(know))
    hit = _CACHE.get(key)
    if hit is not None and hit[0] is state and hit[1] is settings and hit[2] is know:
        return hit[3]
    found = MappingProxyType(_dynasty(state, settings, know) if settings.mode == "dynasty" else _binary(state, settings))
    _CACHE[key] = (state, settings, know, found)
    while len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)
    return found


def turned(state: State, settings: Settings, know=None) -> dict[int, str]:
    """{team id: outlook} for the teams whose outlook changed with the last result scored (dynasty only)."""
    played = _regular(state.results)
    if settings.mode != "dynasty" or len(played) < CONTEND_FROM - 1 or rs.rookie_draft(state):
        return {}
    leans = _groups(state, know)
    before = _walk(state, settings, played[:-1], *leans)
    now = _walk(state, settings, played, *leans)
    return {tid: look for tid, look in now.items() if look != before[tid]}


def _binary(state: State, settings: Settings) -> dict[int, str]:
    """The read every league had before outlooks: in a playoff spot or out of one, once the race forms."""
    if rs.rookie_draft(state):
        race = bool(state.history)
        spot = {row.team_id for row in state.history[-1].standings if row.place <= settings.playoff_teams} if race else set()
    else:
        race = len(_regular(state.results)) >= CONTEND_FROM - 1
        spot = {row["team_id"] for row in rs.standings(state) if row["rank"] <= settings.playoff_teams}
    return {team.id: (CONTEND if team.id in spot else REBUILD) if race else HOLD for team in state.teams}


def _regular(results: Sequence[WeekResult]) -> list[WeekResult]:
    return [result for result in results if not result.playoff]


def _dynasty(state: State, settings: Settings, know) -> dict[int, str]:
    old, young = _groups(state, know)
    if rs.rookie_draft(state):
        return _from_history(state, settings, old, young)
    return _walk(state, settings, _regular(state.results), old, young)


def _walk(state: State, settings: Settings, played: Sequence[WeekResult], old: frozenset[int],
          young: frozenset[int]) -> dict[int, str]:
    """Last season's outlook, then one step a week from the race's first week through `played`."""
    current = _from_history(state, settings, old, young)
    wins = {team.id: 0.0 for team in state.teams}
    points = dict.fromkeys(wins, 0.0)
    for week, result in enumerate(played, start=1):
        for home, away in result.matchups:
            for mine, theirs in ((home, away), (away, home)):
                scored, allowed = result.scores.get(mine, 0.0), result.scores.get(theirs, 0.0)
                points[mine] += scored
                wins[mine] += 1.0 if scored > allowed else 0.5 if scored == allowed else 0.0
        if week >= CONTEND_FROM - 1:
            odds = _odds(wins, points, settings.playoff_teams, len(state.schedule) - week)
            current = {tid: _step(current[tid], odds[tid], tid in old, tid in young) for tid in current}
    return current


def _odds(wins: Mapping[int, float], points: Mapping[int, float], spots: int, left: int) -> dict[int, float]:
    """Each team's chance of ending on its side of the playoff line or crossing to the right one (module docstring)."""
    order = sorted(wins, key=lambda tid: (-wins[tid], -points[tid], tid))
    if spots >= len(order):
        return dict.fromkeys(order, 1.0)
    last_in, first_out = wins[order[spots - 1]], wins[order[spots]]
    spread = math.sqrt(GAME_VAR * max(left, 0))
    found = {}
    for rank, tid in enumerate(order):
        gap = wins[tid] - first_out + TIEBREAK if rank < spots else wins[tid] - last_in - TIEBREAK
        found[tid] = (1.0 if gap > 0 else 0.0) if spread == 0 else 0.5 * (1 + math.erf(gap / spread / math.sqrt(2)))
    return found


def _step(previous: str, odds: float, old: bool, young: bool) -> str:
    if odds >= (LEAVE_CONTEND if previous == CONTEND else ENTER_CONTEND):
        return CONTEND
    if young:
        return HOLD
    enter = OLD_ENTER_REBUILD if old else ENTER_REBUILD
    return REBUILD if odds < enter + (HYSTERESIS if previous == REBUILD else 0.0) else HOLD


def _from_history(state: State, settings: Settings, old: frozenset[int], young: frozenset[int]) -> dict[int, str]:
    """Last season's finish carried over (HOLD for everyone in a league's first season)."""
    if not state.history:
        return {team.id: HOLD for team in state.teams}
    places = {row.team_id: row.place for row in state.history[-1].standings}
    spots = settings.playoff_teams
    bottom = spots + (len(state.teams) - spots) // 2       # past it: the bottom half of the non-playoff teams

    def last_year(tid: int) -> str:
        place = places.get(tid, len(state.teams))
        if place <= spots:
            return CONTEND
        if tid in young:
            return HOLD
        return REBUILD if tid in old or place > bottom else HOLD
    return {team.id: last_year(team.id) for team in state.teams}


def age_lean(know, player_ids: Sequence[int]) -> float:
    """The mean of log(multiplier) over the players with a known age, weighted by one-season value (0 when none)."""
    ages = getattr(know, "age", None) or {}
    marks = [(know.by_id[pid].chart, replay_dynasty_age.multiplier(know.by_id[pid].position, ages[pid]))
             for pid in player_ids if pid in ages and pid in know.by_id]
    # weighted by one-season value (a dynasty chart already carries the multiple), on the log: one very young
    # player must not decide a roster's group
    weighted = [(chart / mark, math.log(mark)) for chart, mark in marks if mark > 0]
    total = sum(chart for chart, _ in weighted)
    return sum(chart * tilt for chart, tilt in weighted) / total if total > 0 else 0.0


def _groups(state: State, know) -> tuple[frozenset[int], frozenset[int]]:
    """(old, young): the teams in the league's oldest and youngest third by age lean; nobody without ages."""
    if know is None or not getattr(know, "age", None):
        return frozenset(), frozenset()
    leans = {team.id: age_lean(know, rs.held(team)) for team in state.teams}
    if len(leans) < 3:
        return frozenset(), frozenset()
    low, high = statistics.quantiles(leans.values(), n=3)
    return (frozenset(tid for tid, lean in leans.items() if lean < low),
            frozenset(tid for tid, lean in leans.items() if lean > high))
