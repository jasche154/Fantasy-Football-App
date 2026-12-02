"""Replay League: where each team's rookie pick will fall in the next draft, as odds (dynasty; read by replay_picks).

The next draft's order is `replay_offseason.rookie_slots`: the teams outside the playoffs by regular-season record,
worst first (or by its lottery), then the playoff teams by final place, the champion last; slot s picks s-th in
every round. `slot_odds` gives each team's chance of each slot from what is known now, nothing later:
- The regular season: a team's final wins are its wins now plus each game left won with the normal chance its
  projected weekly score beats its scheduled opponent's (`_strengths`: its best skill lineup's projected points a
  week over the regular season left, from the week's Knowledge, its edge kept at STRENGTH_KEEP; a weekly score
  varies by WEEK_CV of the league's average, and a team's level for the rest of the season by TEAM_CV, shared by
  all its games; rosters as held now with this week's trades undone, `_rosters`). So in August a stacked team's pick is cheap and a weak team's dear, and one result moves a pick only as
  much as one game in fourteen does. Without a Knowledge every game is a coin flip (replay_outlook's race model). A
  team finishes behind every team with more final wins; on equal wins the points decide: points so far plus its
  projection, the lead holding with the normal chance it survives the games left. Given its own final wins the
  others are independent, so its rank is a Poisson-binomial sum, mixed over its own record. The rank table is then
  balanced (`_balanced`) so each rank is held by exactly one team in all and the league's picks keep their worth.
- The bracket: every game is a coin flip. A bye team or a semi-finalist ends 1-4 with even odds; a first-round team
  of a three-round bracket 1-4 or (losing) one of 5..P; the final's two teams 1-2, the third-place game's 3-4; a
  first-round loser one of 5..P until the final week is played. Then every place is known.
- The lottery (`replay_offseason._lottery`): the n teams outside the playoffs, worst first, drawn with weights n..1
  without replacement: exact odds over the subsets drawn so far.
Pure; cached on the state's results, the rosters and the Knowledge.
"""
import math
import statistics
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from functools import lru_cache

from services import lineup_gain, replay_bracket, replay_pool, replay_state as rs, replay_values as rv
from services.replay_pool import SKILL
from services.replay_state import Settings, State
from services.replay_values import Knowledge

Odds = tuple[float, ...]             # index s - 1: the chance of slot s
# Measured, not fitted by a CLI: on the 10 finished Replay leagues of the testers' database (1,680 team-weeks) a team's
# weekly score varies around its own season mean by 21.3 points on a 112-point average (0.19), x 1.04 for the mean's
# lost degree of freedom over 14 weeks. A game's odds: the normal chance one weekly score beats the other.
WEEK_CV = 0.20
# Measured likewise: 12 CPU-only dynasty seasons on that database (2019 and 2023, 144 team-seasons) scored 0.905 of
# a team's week-1 projected edge over the league average a week (standard error about 0.2): projections are nearly
# fair, a little too confident.
STRENGTH_KEEP = 0.9
# And in those seasons a team's actual average beat what its projection said by 8.8 points a week (one standard
# deviation), of which the 14 weeks' own noise explains 5.7: the rest, 6.7 on a 130-point average, is a level the
# projection misses for the whole season (trades, injuries, breakouts). Every game a team has left shares it.
TEAM_CV = 0.05
GAUSS_HERMITE = ((-2.856970, 0.011257), (-1.355626, 0.222076), (0.0, 0.533333), (1.355626, 0.222076),
                 (2.856970, 0.011257))      # five-point rule for a standard normal: (node, weight)
BALANCE_TOLERANCE = 1e-7            # alternate row / column scaling until every column sums to 1 within this...
BALANCE_STEPS = 300                  # ...or this many rounds (a nearly settled table converges slowly; 1e-5 then)

_CACHE: OrderedDict = OrderedDict()
_CACHE_SIZE = 16
replay_pool.CLEAR_HOOKS.append(_CACHE.clear)


def slot_odds(state: State, settings: Settings, know: Knowledge | None = None) -> Mapping[int, Odds]:
    """{team id: its odds of each slot in the next rookie draft} as known now (module docstring). `know`: the week's
    Knowledge, for each team's projected strength; None plays every game left as a coin flip."""
    rosters = tuple(sorted(_rosters(state).items())) if know is not None else ()
    key = (id(state.results), id(state.schedule), id(know), rosters, settings)
    hit = _CACHE.get(key)
    if hit is not None and hit[0] is state.results and hit[1] is state.schedule and hit[2] is know:
        return hit[3]
    found = _slot_odds(state, settings, know)
    _CACHE[key] = (state.results, state.schedule, know, found)
    while len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)
    return found


def _slot_odds(state: State, settings: Settings, know: Knowledge | None) -> dict[int, Odds]:
    teams, spots = len(state.teams), settings.playoff_teams
    regular = [result for result in state.results if not result.playoff]
    left = max(len(state.schedule) - len(regular), 0)
    if not regular and (know is None or not left):
        return {team.id: (1.0 / teams,) * teams for team in state.teams}
    rows = rs.standings(state)
    if left:
        strength = _strengths(state, settings, know) if know is not None else None
        ranks = _rank_odds(*_race(rows, state.schedule[len(regular):], strength, regular))
    else:
        ranks = {row["team_id"]: _point(row["rank"], teams) for row in rows}
    bracket = _bracket_places(state, settings) if not left else {}
    lottery = _lottery_odds(teams - spots) if settings.rookie_order == "lottery" else None
    found = {}
    for team_id, by_rank in ranks.items():
        odds = [0.0] * teams
        for rank, chance in enumerate(by_rank, start=1):
            if chance <= 0:
                continue
            if rank > spots:            # outside the playoffs: N + 1 - rank, or the lottery's odds from the worst up
                draw = lottery[teams - rank] if lottery else _point(teams + 1 - rank, teams - spots)
                for slot, p in enumerate(draw):
                    odds[slot] += chance * p
            else:                       # a playoff team picks after them all: slot N + 1 - its final place
                places = bracket.get(team_id) or _seed_places(rank, spots)
                for place, p in places.items():
                    odds[teams - place] += chance * p
        found[team_id] = tuple(odds)
    return found


def _rosters(state: State) -> dict[int, tuple[int, ...]]:
    """{team: the players its strength is read from}: who it holds now with this week's trades undone, so a trade
    moves pick prices only once a game has been played with the roster it left (a team can't dump its starters, sell
    its own first dear and buy them back the same week). Waiver moves count at once: they are not that lever."""
    held = {team.id: set(rs.counted(team)) for team in state.teams}
    for offer in reversed(state.offers):
        if offer.status != "accepted" or offer.week != state.week:
            continue
        give, get = (tuple(pid for pid in ids if pid >= 0) for ids in (offer.give, offer.get))
        if offer.from_team in held and offer.to_team in held:
            held[offer.from_team] = (held[offer.from_team] - set(get)) | set(give)
            held[offer.to_team] = (held[offer.to_team] - set(give)) | set(get)
    return {team: tuple(sorted(ids)) for team, ids in held.items()}


def _strengths(state: State, settings: Settings, know: Knowledge) -> dict[int, float]:
    """{team: its best skill lineup's projected points a week} over the regular-season weeks left, from the week's
    Knowledge (rest-of-season values, injuries and byes included) on `_rosters`, the way replay_trades scores a
    roster's season; each team's edge over the league's average kept at STRENGTH_KEEP."""
    first = max(1, know.week)
    weeks = range(first, max(settings.regular_season_weeks, first) + 1)
    horizon = lineup_gain.Horizon(first, {week: 1.0 / len(weeks) for week in weeks})
    projector = rv.projector(know)
    raw = {team: lineup_gain.season_points([know.by_id[pid] for pid in held
                                            if pid in know.by_id and know.by_id[pid].position in SKILL],
                                           horizon, projector, know.league)
           for team, held in _rosters(state).items()}
    mean = statistics.fmean(raw.values())
    return {team: mean + STRENGTH_KEEP * (points - mean) for team, points in raw.items()}


def _race(rows: Sequence[dict], games: Sequence[rs.Matchups], strength: Mapping[int, float] | None,
          regular: Sequence[rs.WeekResult]) -> tuple:
    """`_rank_odds`' inputs, all plain tuples (it is cached on them): each team's (id, wins, points so far), its odds
    of each number of wins still to come (game by game against its scheduled opponents), the points it is projected
    to add, and the spread of the points gap between two teams by the end."""
    average = statistics.fmean(strength.values()) if strength else 0.0
    sd = WEEK_CV * average if strength else _weekly_sd(regular)
    level = TEAM_CV * average                       # a team's true level around its projection (0: coin flips)
    table = tuple((row["team_id"], row["wins"] + 0.5 * row["ties"], row["points_for"]) for row in rows)
    futures, extra = [], []
    for team, _, _ in table:
        opponents = [them for week in games for pair in week if team in pair for them in pair if them != team]
        if strength and sd > 0:
            game = math.sqrt(2 * sd ** 2 + level ** 2)      # one game's gap, the opponent's level unknown too
            odds = [0.0] * (len(opponents) + 1)
            for node, weight in GAUSS_HERMITE:      # its own level holds for every game it has left: mixed over
                mine = strength[team] + node * level
                for wins, p in enumerate(_wins_odds([_normal((mine - strength[them]) / game) for them in opponents])):
                    odds[wins] += weight * p
        else:
            odds = _wins_odds([0.5] * len(opponents))
        futures.append(tuple(round(p, 9) for p in odds))
        extra.append(round(strength[team] * len(opponents), 2) if strength else 0.0)
    left = max((len(future) - 1 for future in futures), default=0)
    return table, tuple(futures), tuple(extra), round(math.sqrt(2 * left * sd ** 2 + 2 * (left * level) ** 2), 2)


def _normal(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def _wins_odds(chances: Sequence[float]) -> list[float]:
    """The odds of each number of wins from games won with these chances (Poisson-binomial)."""
    odds = [1.0]
    for p in chances:
        odds = [a * (1 - p) + b * p for a, b in zip([*odds, 0.0], [0.0, *odds])]
    return odds


def _point(position: int, size: int) -> Odds:
    return tuple(1.0 if i == position - 1 else 0.0 for i in range(size))


def _uniform(places: range) -> dict[int, float]:
    return {place: 1.0 / len(places) for place in places}


def _mix(*parts: dict[int, float]) -> dict[int, float]:
    found: dict[int, float] = {}
    for part in parts:
        for place, p in part.items():
            found[place] = found.get(place, 0.0) + p / len(parts)
    return found


def _seed_places(seed: int, spots: int) -> dict[int, float]:
    """A seed's final-place odds before the bracket starts: a bye or a 4-team bracket's seed ends 1-4 alike; a
    first-round team of a three-round bracket wins into that or loses into the 5..P pool."""
    top = _uniform(range(1, 5))
    if rs.playoff_rounds(spots) == 2 or seed <= 2 ** rs.playoff_rounds(spots) - spots:
        return top
    return _mix(top, _uniform(range(5, spots + 1)))


def _bracket_places(state: State, settings: Settings) -> dict[int, dict[int, float]]:
    """{playoff team: final-place odds} once the regular season is over, as far as the bracket is played."""
    spots, first = settings.playoff_teams, settings.regular_season_weeks + 1
    seeds = replay_bracket.playoff_seeds(state)[:spots]
    played = sum(result.playoff for result in state.results)
    week = first + played
    if week > settings.end_week:            # the final is played: every place is known
        return {row["team_id"]: {row["place"]: 1.0} for row in replay_bracket.final_standings(state, settings)
                if row["place"] <= spots}
    if played == 0:
        return {team: _seed_places(seed, spots) for seed, team in enumerate(seeds, start=1)}
    games = replay_bracket.title_games(state, settings, week)
    pool = _uniform(range(5, spots + 1)) if spots > 4 else {}
    if week == settings.end_week:           # the final, then the third-place game
        final, third = (games[0], games[1]) if len(games) > 1 else (games[0], ())
        return {team: _uniform(range(1, 3)) if team in final else _uniform(range(3, 5)) if team in third else pool
                for team in seeds}
    alive = {team for game in games for team in game}
    return {team: _uniform(range(1, 5)) if team in alive else pool for team in seeds}


def _weekly_sd(results: Sequence[rs.WeekResult]) -> float:
    """The spread of one team's score in a week, from every score this season so far (0 with fewer than two)."""
    scores = [score for result in results for score in result.scores.values()]
    return statistics.pstdev(scores) if len(scores) > 1 else 0.0


@lru_cache(maxsize=64)
def _rank_odds(rows: tuple[tuple[int, float, float], ...], futures: tuple[Odds, ...], extra: tuple[float, ...],
               spread: float) -> dict[int, list[float]]:
    """{team: odds of each final regular-season rank} from (team, wins, points so far), each team's odds of the wins
    still to come and the points it is projected to add. Cached on those numbers: a request rebuilds the state and
    the standings repeat all week. Read only."""
    wins = {team: won for team, won, _ in rows}
    final = {team: scored + more for (team, _, scored), more in zip(rows, extra)}
    future = dict(zip(wins, futures))

    def ahead(other: int, mine: float, tie: float) -> float:
        """The chance `other` ends above my final `mine` wins (`tie`: its share of equal wins)."""
        return sum(p * (1.0 if wins[other] + k > mine else tie if wins[other] + k == mine else 0.0)
                   for k, p in enumerate(future[other]))

    def tiebreak(other: int, me: int) -> float:
        lead = final[other] - final[me]
        if spread > 0:
            return 0.5 * (1 + math.erf(lead / spread / math.sqrt(2)))
        return 0.5 if lead == 0 else float(lead > 0)

    table = {}
    for me in wins:
        by_rank = [0.0] * len(rows)
        ties = {other: tiebreak(other, me) for other in wins if other != me}
        for k, p_me in enumerate(future[me]):
            counts = [1.0]                                  # Poisson-binomial: how many end above me
            for other, tie in ties.items():
                q = ahead(other, wins[me] + k, tie)
                counts = [a * (1 - q) + b * q for a, b in zip([*counts, 0.0], [0.0, *counts])]
            for above, p in enumerate(counts):
                by_rank[above] += p_me * p
        table[me] = by_rank
    return _balanced(table)


def _balanced(table: dict[int, list[float]]) -> dict[int, list[float]]:
    """The rank table scaled so every team's row and every rank's column sum to 1 (Sinkhorn): independent games
    alone do not hand each rank to exactly one team."""
    teams = list(table)
    rows = [list(table[team]) for team in teams]
    for _ in range(BALANCE_STEPS):
        columns = [sum(row[r] for row in rows) or 1.0 for r in range(len(teams))]
        if max(abs(column - 1.0) for column in columns) < BALANCE_TOLERANCE:
            break
        rows = [[value / columns[r] for r, value in enumerate(row)] for row in rows]
        rows = [[value / (sum(row) or 1.0) for value in row] for row in rows]
    return dict(zip(teams, rows))


@lru_cache(maxsize=16)
def _lottery_odds(size: int) -> tuple[Odds, ...]:
    """[k][j]: the chance the k-th worst team outside the playoffs draws slot j + 1 (weights size..1, drawn in turn
    without replacement), over every subset drawn before it."""
    if size <= 0:
        return ()
    weights = list(range(size, 0, -1))
    total = sum(weights)
    reach = {0: 1.0}                     # subset drawn so far (bitmask) -> its chance
    odds = [[0.0] * size for _ in range(size)]
    for drawn in range(size):
        after: dict[int, float] = {}
        for mask, chance in reach.items():
            rest = total - sum(w for i, w in enumerate(weights) if mask >> i & 1)
            for k, w in enumerate(weights):
                if mask >> k & 1:
                    continue
                p = chance * w / rest
                odds[k][drawn] += p
                after[mask | 1 << k] = after.get(mask | 1 << k, 0.0) + p
        reach = after
    return tuple(tuple(row) for row in odds)
