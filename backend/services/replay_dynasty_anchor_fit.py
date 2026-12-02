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

Week t's share of the season s = t / (S's last regular week + 1): 0 at the draft, 1 with every game seen. The weight
is full x s^power (`curve`): 0 at the draft (the user's rule: a listed player is priced at the August market), `full`
the weight a full season of evidence earns, per position by least squares given the power, which the positions share
and is the smoothest of POWER_GRID the leave-one-season-out error over every week does not punish (POWER_TOLERANCE).

The players the season's list lacks (on S + 1's) are rows too (`listed` false, with the parts of every stand-in
rule, `_stand_ins`); they do not shape the weights. `stand_in_report` scores each rule of
replay_dynasty_anchor.STAND_IN_RULES on them, leave one season out, on the listed players' weights (their own fitted
path lost to the shared one on every rule): 2018-2024, 157 player-seasons, RMSE of the log value over every week /
at the end and mean Spearman: mixed (the floored anchor blended in chart points, replay_dynasty_anchor.mix) 1.141 /
0.897, 0.452 / 0.587; previous (last season's list aged a year) 1.220 / 0.974, 0.445 / 0.586; floored (the preseason
value, at least the list's last pick, blended geometrically) 1.254 / 0.993, 0.456 / 0.590; none (the live value)
1.406 / 1.174, 0.462 / 0.595; present (the preseason value) 1.464 / 1.087, 0.482 / 0.619. Mixed wins on the 17 who
reached 300 by week 9 (1.058 against floored's 1.224) and on the other 140 (1.151 against 1.258) alike.
"""
import logging
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence

log = logging.getLogger(__name__)

POSITIONS = ("QB", "RB", "WR", "TE")
POWER_GRID = (0.05, 0.1, 0.15, 0.2, 0.25, 0.33, 0.5, 0.75, 1.0, 1.5, 2.0)
# Hand-set: the curve rises from 0 at the draft (the user's rule: a listed player is priced at the August market), and
# the evidence wants most of its weight from week 1 (the week-1 model, preseason ranks made after the list, earns half
# the weight): the smallest powers jump from 0 to 0.55 between the draft and week 1. The fit takes the smoothest path
# (the largest power) whose leave-one-season-out error over every week is within this share of the best.
POWER_TOLERANCE = 0.005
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
        earlier = (replay_pool.load_season_data(session, season - 1, "ppr", None, "ppr").dynasty_adp
                   if season - 1 in replay_pool.ready_seasons(session) else {})
        skill = {pid for pid, p in data.players.items() if p.position in POSITIONS and pid in later.dynasty_adp}
        both = {pid: pick for pid, pick in data.dynasty_adp.items() if pid in skill}
        if not both:
            replay_pool.clear_cache()
            continue
        settings = settings_for(season, "regular", "ppr", 12)
        league, view = rv.league_settings(settings), replay_dynasty.view(data)
        live: dict[int, dict[int, float]] = defaultdict(dict)
        with replay_dynasty_anchor.unanchored():
            for week in range(1, data.last_week + 2):
                know = rv.knowledge(view, league, week, data.last_week, 0)
                for pid in skill:
                    if pid in know.by_id:
                        live[pid][week] = math.log(max(MIN_LIVE, know.by_id[pid].healthy_chart))
        stand_ins = _stand_ins(view, league, skill - set(both), earlier)
        for pid in skill:
            position, age = data.players[pid].position, data.age.get(pid)
            aging = (replay_dynasty_age.multiplier(position, age + 1) / replay_dynasty_age.multiplier(position, age)
                     if age is not None else 1.0)
            row = {"season": season, "player_id": pid, "name": data.players[pid].name, "position": position,
                   "last_week": data.last_week, "listed": pid in both,
                   "target": math.log(pick_value(later.dynasty_adp[pid])) - math.log(aging), "live": live[pid]}
            found.append({**row, "anchor": math.log(pick_value(both[pid]))} if pid in both
                         else {**row, "stand_in": stand_ins[pid]})
        log.info("%d: %d players on both lists, %d on next year's only", season, len(both), len(skill) - len(both))
        replay_pool.clear_cache()
    return found


def _stand_ins(view, league, pids, earlier: Mapping[int, float]) -> dict[int, dict]:
    """{player the season's list lacks: the parts of every stand-in rule (replay_dynasty_anchor.stand_in)}: his
    preseason dynasty value `pre` (0 without a preseason price), his preseason rookie `floor`, the value of the list's
    `last` pick and last season's list value aged a year (`previous`, 0 if not listed then)."""
    from services import replay_chart, replay_dynasty_value, replay_freeze

    _, curve, _ = replay_freeze.chart_view(view, league)
    priced = replay_chart.pre_picks(curve, 0)
    floors = replay_dynasty_value.floors(curve, preseason=True)
    last = replay_chart.pick_value(max(view.dynasty_adp.values()))
    out = {}
    for pid in pids:
        position = view.players[pid].position
        pre = replay_chart._lifted(curve, pid, position, replay_chart.pick_value(priced[pid])) if pid in priced else 0.0
        out[pid] = {"pre": pre, "floor": floors.get(pid, 0.0), "last": last,
                    "previous": _aged(view, pid, position, earlier.get(pid))}
    return out


def _aged(data, player_id: int, position: str, pick: float | None) -> float:
    """pick_value(last season's list pick) a year older (x m(age) / m(age - 1), saturating); 0 without a pick."""
    from services import replay_dynasty_age
    from services.replay_chart import CHART_MAX, pick_value

    if pick is None:
        return 0.0
    age = data.age.get(player_id)
    ratio = (replay_dynasty_age.multiplier(position, age) / replay_dynasty_age.multiplier(position, age - 1)
             if age is not None else 1.0)
    return CHART_MAX * replay_dynasty_age.saturated(pick_value(pick) / CHART_MAX, ratio)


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
    """0-1: the share of the season seen by `week`: 0 at the draft (week 0), 1 with every regular game played."""
    return min(1.0, max(0.0, week / (last_week + 1)))


def curve(full: float, power: float, s: float) -> float:
    """The weight at season share `s`: 0 at the draft (the August market alone), `full` with the whole season seen."""
    return full * s ** power


def _shaped(found: Cells, last_weeks: Mapping[int, int], power: float, skip: int | None) -> dict[str, float]:
    """{position: full} for this power, without season `skip`: y = full g x by least squares (g = s^power), from the
    cells' sums; clipped to 0-1."""
    out = {}
    for position, by_season in found.items():
        gxy = ggxx = 0.0
        for season, weeks in by_season.items():
            if season == skip:
                continue
            for week, (_, sxx, sxy, _) in weeks.items():
                g = share(week, last_weeks[season]) ** power
                gxy, ggxx = gxy + g * sxy, ggxx + g * g * sxx
        out[position] = min(1.0, max(0.0, gxy / ggxx)) if ggxx > 0 else 1.0
    return out


def weight_of(fitted: Mapping[str, float], power: float, position: str, week: int, last_week: int) -> float:
    return curve(fitted.get(position, 1.0), power, share(week, last_week))


def error(weeks: Mapping[int, Sequence[float]], weight) -> tuple[float, float]:
    """(sum of squared errors, n) of the line y - a = w (l - a) over these weeks, `weight(week)` the w."""
    sse = n = 0.0
    for week, (count, sxx, sxy, syy) in weeks.items():
        w = weight(week)
        sse, n = sse + syy - 2 * w * sxy + w * w * sxx, n + count
    return sse, n


def fit_power(found: Cells, last_weeks: Mapping[int, int]) -> float:
    """The largest POWER_GRID power whose leave-one-season-out squared error over every week is within POWER_TOLERANCE
    (on the RMSE) of the best power's: the smoothest path out of the draft the out-of-sample error does not punish."""
    def held(power: float) -> float:
        total = 0.0
        for season in last_weeks:
            full = _shaped(found, last_weeks, power, season)
            for position, by_season in found.items():
                total += error(by_season.get(season, {}),
                               lambda week: weight_of(full, power, position, week, last_weeks[season]))[0]
        return total
    errors = {power: held(power) for power in POWER_GRID}
    best = min(errors.values())
    return max(power for power, total in errors.items() if total <= best * (1 + POWER_TOLERANCE) ** 2)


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
    return {"smoothing": smoothing, "power": power,
            "weights": {p: round(full, 3) for p, full in sorted(_shaped(found, last_weeks, power, None).items())},
            "seasons": sorted(last_weeks), "last_weeks": {str(s): w for s, w in sorted(last_weeks.items())},
            "players": int(sum(weeks[min(weeks)][0] for by in found.values() for weeks in by.values() if weeks)),
            "free_weeks": {p: {str(w): v for w, v in ws.items()} for p, ws in free_weeks(found).items()},
            "leave_one_out_rmse": report(found, last_weeks, power),
            "cells": {p: {str(s): {str(w): [round(v, 6) for v in c] for w, c in sorted(weeks.items())}
                          for s, weeks in sorted(by.items())} for p, by in sorted(found.items())}}


def fit_rows(found: Sequence[Mapping]) -> dict:
    """The fit from `rows`: the SMOOTHING_GRID smoothing with the least leave-one-season-out error over every week
    (each at its own best power), then `fit_cells` at it on the listed players; the error of each smoothing is kept
    (`by_smoothing`), and the stand-in rules for the players the list lacks are compared (`stand_ins`)."""
    listed = [row for row in found if row.get("listed", True)]
    last_weeks = {row["season"]: row["last_week"] for row in listed}
    tried = {}
    for smoothing in SMOOTHING_GRID:
        found_cells = cells(smoothed_rows(listed, smoothing))
        tried[smoothing] = held_error(found_cells, last_weeks, fit_power(found_cells, last_weeks))
    best = min(tried, key=tried.get)
    today = report(cells(listed), last_weeks, 1.0)          # w = 1 on this week's live alone: today's model
    fitted = fit_cells(cells(smoothed_rows(listed, best)), last_weeks, best)
    return {**fitted, "by_smoothing": {str(k): round(v, 4) for k, v in tried.items()},
            "today_rmse": {mark: by_name["live"] for mark, by_name in today.items()},
            "stand_ins": stand_in_report(smoothed_rows(found, best), last_weeks, fitted["power"])}


def stand_in_report(found: Sequence[Mapping], last_weeks: Mapping[int, int], power: float) -> dict:
    """{rule: {"unlisted" | "all": {RMSE and mean Spearman of the log value at the season's end and over every
    week}}}, leave one season out: each replay_dynasty_anchor.STAND_IN_RULES rule anchors the players the season's
    list lacks (on the weights fitted on the listed players without the season); "all" pools both groups."""
    from services.replay_dynasty_anchor import STAND_IN_RULES, mix, stand_in

    listed_cells = cells([row for row in found if row["listed"]])
    held = {season: _shaped(listed_cells, last_weeks, power, season) for season in last_weeks}
    out = {}
    for rule in STAND_IN_RULES:
        by_group: dict = {"unlisted": defaultdict(list), "all": defaultdict(list)}
        for row in found:
            anchor = row["anchor"] if row["listed"] else _log_or_none(stand_in(**row["stand_in"], rule=rule))
            for week, live in row["live"].items():
                w = weight_of(held[row["season"]], power, row["position"], int(week), row["last_week"])
                if anchor is None:
                    guess = live
                elif rule == "mixed" and not row["listed"]:
                    guess = math.log(mix(math.exp(anchor), live, w))
                else:
                    guess = anchor + w * (live - anchor)
                end = int(week) == row["last_week"] + 1
                for group in (("all",) if row["listed"] else ("unlisted", "all")):
                    by_group[group][(row["season"], int(week), end)].append((guess, row["target"]))
        out[rule] = {group: _scores(by_cell) for group, by_cell in by_group.items()}
    return out


def _log_or_none(value: float) -> float | None:
    return math.log(max(MIN_LIVE, value)) if value > 0 else None


def _scores(by_cell: Mapping[tuple[int, int, bool], Sequence[tuple[float, float]]]) -> dict[str, float]:
    """RMSE and the mean Spearman over (season, week) cells, over every week and at the season's end."""
    from services.replay_chart_eval_stats import spearman

    out = {}
    for mark, keep in (("all", lambda end: True), ("end", lambda end: end)):
        pairs = [pair for (_, _, end), found in by_cell.items() if keep(end) for pair in found]
        rhos = [rho for (_, _, end), found in by_cell.items() if keep(end) and len(found) > 4
                and (rho := spearman([g for g, _ in found], [t for _, t in found])) is not None]
        # None, not a crash at the end of a 15-minute fit, when a narrow --seasons leaves a group empty
        out[f"rmse_{mark}"] = round(math.sqrt(sum((g - t) ** 2 for g, t in pairs) / len(pairs)), 4) if pairs else None
        out[f"spearman_{mark}"] = round(sum(rhos) / len(rhos), 4) if rhos else None
    return out


def fit(session, seasons: Sequence[int]) -> dict:
    found = rows(session, seasons)
    if not found:
        raise ValueError("No two consecutive stored seasons have dynasty lists: nothing written.")
    return fit_rows(found)
