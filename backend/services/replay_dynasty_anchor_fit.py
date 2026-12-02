"""Replay League: fitting how fast a season's evidence moves a dynasty value off its August price
(`python -m services.replay_dynasty_anchor --fit` -> replay_dynasty_anchor.json; the model is in
replay_dynasty_anchor.py).

For every stored season S whose dynasty startup list and S + 1's both exist, each skill player on both lists gives,
for every week t from 1 to the week after S's last regular week (all of its games seen):

    y = log(pick_value(his S + 1 dynasty pick)) - log(m(a + 1) / m(a))     next August's price, aged back a year
    a = log(pick_value(his S dynasty pick))                                 the anchor
    l = log(his dynasty chart in week t without the anchor)                 "live": today's model of that week

m the age multiple (replay_dynasty_age.multiplier) at his age a, so a player growing a year older is not read as
evidence against him. The model's value is anchor^(1 - w) x live^w (a blend of picks: log pick_value is linear in
the pick), so y - a = w (l - a) is a least-squares line through the origin; the per (position, season, week) sums
n, Sxx = sum (l - a)^2, Sxy = sum (y - a)(l - a), Syy = sum (y - a)^2 are all a fit needs and are kept in the JSON
(`cells`), so `held_out(season)` refits without a season with no database.

Week t's share of the season s = (t - 1) / S's last regular week. The weight is start + (full - start) x s^power
(`curve`): `full` the weight a full season of evidence earns, `start` what the week-1 model (preseason ranks and
projections, made later than the August list) earns before any game, both per position by least squares given the
power, which the positions share and is chosen from POWER_GRID by leave-one-season-out error summed over every
week.
"""
import logging
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence

log = logging.getLogger(__name__)

POSITIONS = ("QB", "RB", "WR", "TE")
POWER_GRID = tuple(round(0.25 * n, 2) for n in range(1, 17))      # 0.25 .. 4.0
SMOOTHING_GRID = tuple(round(0.1 * n, 1) for n in range(1, 11))   # 0.1 .. 1.0 (1.0: this week's live alone)
MIN_LIVE = 1.0          # chart points: a live value of 0 (no projection, no rank) is read as this, as in the model

Cells = Mapping[str, Mapping[int, Mapping[int, Sequence[float]]]]   # position -> season -> week -> [n, Sxx, Sxy, Syy]


def rows(session, seasons: Sequence[int]) -> list[dict]:
    """Every (season, player) on both lists with his anchor, aged target and live log value by week (module
    docstring). Live values are today's model with the anchor off (replay_dynasty_anchor.unanchored)."""
    from services import replay_dynasty, replay_dynasty_age, replay_dynasty_anchor, replay_pool, replay_values as rv
    from services.replay_chart import pick_value
    from services.replay_chart_eval import settings_for

    found = []
    for season in seasons:
        data = replay_pool.load_season_data(session, season, "ppr", None, "ppr")
        later = replay_pool.load_season_data(session, season + 1, "ppr", None, "ppr")
        both = {pid: pick for pid, pick in data.dynasty_adp.items()
                if pid in later.dynasty_adp and pid in data.players and data.players[pid].position in POSITIONS}
        if not both:
            replay_pool.clear_cache()
            continue
        settings = settings_for(season, "regular", "ppr", 12)
        league, view = rv.league_settings(settings), replay_dynasty.view(data)
        live: dict[int, dict[int, float]] = defaultdict(dict)
        with replay_dynasty_anchor.unanchored():
            for week in range(1, data.last_week + 2):
                know = rv.knowledge(view, league, week, data.last_week, 0)
                for pid in both:
                    if pid in know.by_id:
                        live[pid][week] = math.log(max(MIN_LIVE, know.by_id[pid].healthy_chart))
        for pid, pick in both.items():
            position, age = data.players[pid].position, data.age.get(pid)
            aging = (replay_dynasty_age.multiplier(position, age + 1) / replay_dynasty_age.multiplier(position, age)
                     if age is not None else 1.0)
            found.append({"season": season, "player_id": pid, "name": data.players[pid].name, "position": position,
                          "last_week": data.last_week, "anchor": math.log(pick_value(pick)),
                          "target": math.log(pick_value(later.dynasty_adp[pid])) - math.log(aging),
                          "live": live[pid]})
        log.info("%d: %d players on both lists", season, len(both))
        replay_pool.clear_cache()
    return found


def cells(found: Sequence[Mapping]) -> dict[str, dict[int, dict[int, list[float]]]]:
    """{position: {season: {week: [n, Sxx, Sxy, Syy]}}} (module docstring)."""
    out: dict[str, dict[int, dict[int, list[float]]]] = defaultdict(lambda: defaultdict(dict))
    for row in found:
        y = row["target"] - row["anchor"]
        for week, value in row["live"].items():
            x = value - row["anchor"]
            cell = out[row["position"]][row["season"]].setdefault(int(week), [0.0, 0.0, 0.0, 0.0])
            for n, add in enumerate((1.0, x * x, x * y, y * y)):
                cell[n] += add
    return out


def share(week: int, last_week: int) -> float:
    """0-1: the share of the season played before `week` (its games seen)."""
    return min(1.0, max(0.0, (week - 1) / last_week))


def curve(start: float, full: float, power: float, s: float) -> float:
    """The weight at season share `s`: `start` before any game, `full` with the whole season seen."""
    return start + (full - start) * s ** power


def _shaped(found: Cells, last_weeks: Mapping[int, int], power: float,
            skip: int | None) -> dict[str, tuple[float, float]]:
    """{position: (start, full)} for this power, without season `skip`: y = start (1 - g) x + full g x by least squares
    (g = s^power), from the cells' sums; each clipped to 0-1."""
    out = {}
    for position, by_season in found.items():
        aa = ab = bb = ay = by = 0.0
        for season, weeks in by_season.items():
            if season == skip:
                continue
            for week, (_, sxx, sxy, _) in weeks.items():
                g = share(week, last_weeks[season]) ** power
                aa, ab, bb = aa + (1 - g) ** 2 * sxx, ab + (1 - g) * g * sxx, bb + g * g * sxx
                ay, by = ay + (1 - g) * sxy, by + g * sxy
        det = aa * bb - ab * ab
        if det <= 0:
            out[position] = (1.0, 1.0)
            continue
        start, full = (bb * ay - ab * by) / det, (aa * by - ab * ay) / det
        out[position] = (min(1.0, max(0.0, start)), min(1.0, max(0.0, full)))
    return out


def weight_of(fitted: Mapping[str, tuple[float, float]], power: float, position: str, week: int,
              last_week: int) -> float:
    start, full = fitted.get(position, (1.0, 1.0))
    return curve(start, full, power, share(week, last_week))


def error(weeks: Mapping[int, Sequence[float]], weight) -> tuple[float, float]:
    """(sum of squared errors, n) of the line y - a = w (l - a) over these weeks, `weight(week)` the w."""
    sse = n = 0.0
    for week, (count, sxx, sxy, syy) in weeks.items():
        w = weight(week)
        sse, n = sse + syy - 2 * w * sxy + w * w * sxx, n + count
    return sse, n


def fit_power(found: Cells, last_weeks: Mapping[int, int]) -> float:
    """The POWER_GRID power with the least leave-one-season-out squared error over every week."""
    def held(power: float) -> float:
        total = 0.0
        for season in last_weeks:
            full = _shaped(found, last_weeks, power, season)
            for position, by_season in found.items():
                total += error(by_season.get(season, {}),
                               lambda week: weight_of(full, power, position, week, last_weeks[season]))[0]
        return total
    return min(POWER_GRID, key=held)


def report(found: Cells, last_weeks: Mapping[int, int], power: float) -> dict:
    """Leave-one-season-out RMSE of y (log value) at the season's end, mid-season and over every week: the fitted
    weights, the live value of these cells alone (w = 1) and the anchor alone (w = 0), by position and over all."""
    marks = {"end": lambda week, last: week == last + 1, "mid": lambda week, last: week == last // 2 + 1,
             "all": lambda week, last: True}
    sums: dict = defaultdict(lambda: [0.0, 0.0])
    for season in last_weeks:
        full = _shaped(found, last_weeks, power, season)
        last = last_weeks[season]
        for position, by_season in found.items():
            for mark, keep in marks.items():
                weeks = {w: c for w, c in by_season.get(season, {}).items() if keep(w, last)}
                for name, weight in (("fitted", lambda w: weight_of(full, power, position, w, last)),
                                     ("live", lambda w: 1.0), ("anchor", lambda w: 0.0)):
                    sse, n = error(weeks, weight)
                    for key in (position, "all"):
                        cell = sums[(mark, name, key)]
                        cell[0], cell[1] = cell[0] + sse, cell[1] + n
    return {mark: {name: {key: round(math.sqrt(s / n), 3) for (m, nm, key), (s, n) in sums.items()
                          if m == mark and nm == name and n}
                   for name in ("fitted", "live", "anchor")} for mark in marks}


def free_weeks(found: Cells) -> dict[str, dict[int, float]]:
    """{position: {week: w}}: each week's own least-squares weight over every season (the shape check)."""
    out: dict[str, dict[int, float]] = {}
    for position, by_season in found.items():
        sums: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for weeks in by_season.values():
            for week, (_, sxx, sxy, _) in weeks.items():
                sums[week][0] += sxy
                sums[week][1] += sxx
        out[position] = {week: round(sxy / sxx, 3) for week, (sxy, sxx) in sorted(sums.items()) if sxx}
    return out


def smoothed_rows(found: Sequence[Mapping], smoothing: float) -> list[dict]:
    """`found` with each week's live replaced by the running mean of log live through it (replay_dynasty_anchor
    .smoothed: moved `smoothing` of the way to each week's)."""
    out = []
    for row in found:
        mean, means = None, {}
        for week in sorted(row["live"], key=int):
            now = row["live"][week]
            mean = now if mean is None else mean + smoothing * (now - mean)
            means[week] = mean
        out.append({**row, "live": means})
    return out


def held_error(found: Cells, last_weeks: Mapping[int, int], power: float) -> float:
    """Leave-one-season-out RMSE over every week at this power."""
    sse = n = 0.0
    for season in last_weeks:
        full = _shaped(found, last_weeks, power, season)
        for position, by_season in found.items():
            add, count = error(by_season.get(season, {}),
                               lambda week: weight_of(full, power, position, week, last_weeks[season]))
            sse, n = sse + add, n + count
    return math.sqrt(sse / n) if n else 0.0


def fit_cells(found: Cells, last_weeks: Mapping[int, int], smoothing: float = 1.0) -> dict:
    """What replay_dynasty_anchor.json holds, from `cells` (of rows smoothed at `smoothing`)."""
    power = fit_power(found, last_weeks)
    return {"smoothing": smoothing, "power": power, "weights": {p: [round(start, 3), round(full, 3)]
                                        for p, (start, full) in sorted(_shaped(found, last_weeks, power, None).items())},
            "seasons": sorted(last_weeks), "last_weeks": {str(s): w for s, w in sorted(last_weeks.items())},
            "players": int(sum(weeks[min(weeks)][0] for by in found.values() for weeks in by.values() if weeks)),
            "free_weeks": {p: {str(w): v for w, v in ws.items()} for p, ws in free_weeks(found).items()},
            "leave_one_out_rmse": report(found, last_weeks, power),
            "cells": {p: {str(s): {str(w): [round(v, 6) for v in c] for w, c in sorted(weeks.items())}
                          for s, weeks in sorted(by.items())} for p, by in sorted(found.items())}}


def fit_rows(found: Sequence[Mapping]) -> dict:
    """The fit from `rows`: the SMOOTHING_GRID smoothing with the least leave-one-season-out error over every week
    (each at its own best power), then `fit_cells` at it; the error of each smoothing is kept (`by_smoothing`)."""
    last_weeks = {row["season"]: row["last_week"] for row in found}
    tried = {}
    for smoothing in SMOOTHING_GRID:
        found_cells = cells(smoothed_rows(found, smoothing))
        tried[smoothing] = held_error(found_cells, last_weeks, fit_power(found_cells, last_weeks))
    best = min(tried, key=tried.get)
    today = report(cells(found), last_weeks, 1.0)          # w = 1 on this week's live alone: today's model
    return {**fit_cells(cells(smoothed_rows(found, best)), last_weeks, best),
            "by_smoothing": {str(k): round(v, 4) for k, v in tried.items()},
            "today_rmse": {mark: by_name["live"] for mark, by_name in today.items()}}


def fit(session, seasons: Sequence[int]) -> dict:
    found = rows(session, seasons)
    if not found:
        raise ValueError("No two consecutive stored seasons have dynasty lists: nothing written.")
    return fit_rows(found)
