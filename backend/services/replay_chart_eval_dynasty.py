"""Replay League dynasty chart against what players really produced over the next seasons (replay_chart_eval
--dynasty). Read-only on the database.

For each real season S with a dynasty list (SeasonData.dynasty_adp) every skill player's preseason chart
(replay_values.knowledge before week 1, a regular 12-team lineup) is scored against his real points over
replacement summed over seasons S..S+YEARS-1 (those the database has: `seasons_used`). A season's points over
replacement: the sum, over the games he played through the league's last week, of his points less that season's
replacement level per game (league.replacement_levels on everyone's rate from MIN_GAMES+ games), floored at 0
(a manager starts someone else rather than lose points); a season he did not play counts 0.

Charts compared on one population (skill players the redraft chart puts at MIN_CHART or more, or the dynasty
list names): "redraft" (the season as a redraft league prices it), "dynasty" (replay_dynasty.view: the live value,
the one-season chart lifted by the age multiple, replay_dynasty_age.saturated, with the rookie floor,
replay_dynasty_value, blended with the dynasty-list anchor, replay_dynasty_anchor), "dynasty_live" (the live value
alone, replay_dynasty_anchor.unanchored: the chart before the anchor), and the two raw lists for reference
("redraft_list": the league-scoring 1-QB ADP, "dynasty_list": replay_dynasty's board). The age curve and the anchor
weights are the ones fitted without the season scored (`held_out`), so no season's own lists shape its weights. Report:
Spearman overall, by position and for "young" players (in their first two seasons, SeasonData.experience 0 or 1),
per season and the mean over seasons. A season's list is needed for the "dynasty_list" reference only: every
season is scored.
"""
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence

import numpy as np

from services import replay_dynasty, replay_dynasty_age, replay_dynasty_anchor, replay_superflex, replay_values as rv
from services.league import replacement_levels
from services.replay_chart_eval_stats import MIN_CHART, spearman
from services.replay_pool import SKILL, SeasonData

YEARS = 3
MIN_GAMES = 3
SEED = 0


def points_over_replacement(data: SeasonData, league, end_week: int) -> dict[int, float]:
    """{skill player: his season's points over replacement} (module docstring)."""
    games: dict[int, list[float]] = defaultdict(list)
    for (pid, week), points in data.actual.items():
        if week <= end_week and pid in data.players and data.players[pid].position in SKILL:
            games[pid].append(points)
    rates = [(data.players[pid].position, sum(g) / len(g)) for pid, g in games.items() if len(g) >= MIN_GAMES]
    level = replacement_levels(rates, league)
    return {pid: max(0.0, sum(p - level[data.players[pid].position] for p in g)) for pid, g in games.items()}


def _adp_chart(data: SeasonData) -> dict[int, float]:
    """A raw list as a chart: minus the pick (a missing player after everyone)."""
    picks = {pid: p.adp for pid, p in replay_superflex.one_qb(data).players.items() if p.adp is not None}
    last = max(picks.values(), default=0.0)
    return {pid: -picks.get(pid, last + 1.0) for pid in data.players}


def charts(data: SeasonData, league, end_week: int) -> dict[str, dict[int, float]]:
    """{variant: {player: preseason chart}} (module docstring)."""
    def chart(season: SeasonData) -> dict[int, float]:
        return {v.player_id: v.chart for v in rv.knowledge(season, league, 1, end_week, SEED).values}
    dynasty = replay_dynasty.view(data)
    with replay_dynasty_age.held_out(data.season), replay_dynasty_anchor.held_out(data.season):
        priced = chart(dynasty)
        with replay_dynasty_anchor.unanchored():
            live = chart(dynasty)
    return {"redraft": chart(data), "dynasty": priced, "dynasty_live": live,
            "redraft_list": _adp_chart(data), "dynasty_list": _adp_chart(dynasty)}


def score(season: SeasonData, later: Sequence[SeasonData], league, end_week: int) -> dict:
    """One season's report: {variant: {"all": rho, position: rho}}, the population and the seasons used."""
    found = charts(season, league, end_week)
    target: dict[int, float] = defaultdict(float)
    for data in (season, *later):
        for pid, value in points_over_replacement(data, league, end_week).items():
            target[pid] += value
    population = sorted(pid for pid, p in season.players.items() if p.position in SKILL and (
        found["redraft"].get(pid, 0.0) >= MIN_CHART or pid in season.dynasty_adp))
    report: dict = {"season": season.season, "seasons_used": [season.season, *(d.season for d in later)],
                    "players": len(population)}
    for name, values in found.items():
        def rho(keep: Callable[[int], bool]) -> float | None:
            pids = [pid for pid in population if keep(pid)]
            found_rho = spearman([values.get(pid, 0.0) for pid in pids], [target[pid] for pid in pids])
            return None if found_rho is None else round(float(found_rho), 3)
        report[name] = {"all": rho(lambda pid: True),
                        **{pos: rho(lambda pid, pos=pos: season.players[pid].position == pos) for pos in SKILL},
                        "young": rho(lambda pid: season.experience.get(pid) in (0, 1))}
    return report


def summarize(reports: Sequence[Mapping]) -> dict:
    """The mean of each variant's Spearman over the seasons."""
    names = [k for k in reports[0] if isinstance(reports[0][k], dict)] if reports else []
    return {name: {key: round(float(np.mean(vals)), 3) if (vals := [r[name][key] for r in reports
                                                                      if r[name][key] is not None]) else None
                   for key in ("all", *SKILL, "young")} for name in names}


def run(session, seasons: Sequence[int], scoring: str, settings_for: Callable) -> dict:
    """Every season of `seasons`, against itself and the next YEARS - 1 seasons stored."""
    from services import replay_pool

    ready = set(replay_pool.ready_seasons(session))
    reports = []
    for season in seasons:
        settings = settings_for(season, "regular", scoring, 12)
        league, end_week = rv.league_settings(settings), settings.end_week
        data = replay_pool.load_season_data(session, season, scoring, None, settings.adp_format)
        later = [replay_pool.load_season_data(session, s, scoring, None, settings.adp_format)
                 for s in range(season + 1, season + YEARS) if s in ready]
        reports.append(score(data, later, league, end_week))
        replay_pool.clear_cache()
    return {"seasons": reports, "mean": summarize(reports)}
