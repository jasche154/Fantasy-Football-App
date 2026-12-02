"""Replay League: what a player's age is worth to a dynasty league.

`multiplier(position, age)` is how much more (above 1) or less (below 1) the dynasty market pays for a player of
that age at that position than a one-season league does: young players carry years of value, old ones are near the
end. Dynasty values (services/replay_dynasty_value.py) and rebuilding CPUs (services/replay_styles.py) read it.

Fitted on the market, not by hand (`python -m services.replay_dynasty_age --fit` -> replay_dynasty_age.json): for
every stored season with a dynasty startup list, each skill player on it and on the league-scoring one-season list
(replay_superflex.one_qb) gives log(pick_value(dynasty pick) / pick_value(one-season pick)), the chart's own
ratio of what the two markets pay. Per position, the mean log ratio by age (weighted by players) is made
non-increasing in age by isotonic regression (pool adjacent violators: the data falls with age at every position,
with noise in the thin cells), and exp() of it is the multiplier; an end age with fewer than MIN_CELL players is pooled
with the next age first (four 21-year-old TEs are not a price), and an age outside the fitted span takes the nearest
end. `leave_one_out` refits without each season and scores its players (RMSE of the log ratio) against the same
fit's flat per-position mean, so the age effect is judged out of sample. The JSON keeps the per-season sums the
curves come from (`cells`), so `held_out(season)` refits without a season with no database: replay_chart_eval
--dynasty scores each season on a curve its own lists did not shape.

Fitted 2018-2025 (1,199 players on both lists): QB 2.01 at 21, 1.82 at 23, 1.39 at 25, 1.20 at 27, 1.12 at 29,
0.87 at 31, 0.84 at 33; RB 1.22, 1.07, 0.90, 0.81, 0.73, 0.52, 0.52; WR 2.10, 1.32, 1.23, 0.92, 0.82, 0.81, 0.63;
TE 3.25, 2.24, 1.39, 0.87, 0.87, 0.71, 0.53. Leave-one-season-out RMSE of the log ratio 0.778 against 0.819 for a
flat per-position ratio (better in 7 of 8 seasons; 2024 is the exception).
"""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse  # noqa: E402
import json
import logging
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from functools import lru_cache
from typing import NamedTuple

log = logging.getLogger(__name__)

FIT_PATH = Path(__file__).with_name("replay_dynasty_age.json")
POSITIONS = ("QB", "RB", "WR", "TE")
REPORT_AGES = (21, 23, 25, 27, 29, 31, 33)
KNEE_GRID = tuple(round(0.025 * n, 3) for n in range(1, 41))   # 1-40 picks of pick_value's TAU 40
KNEE_TIER = 24      # hand-set: the knee is chosen for the order of the dynasty list's first two 12-team rounds
TIERS = (12, 24, 50)
TOP_SHARE = 0.999   # "at the top" in the report: 999+ chart points
MIN_CELL = 10       # hand-set: an end age with fewer players than this is pooled with the next age toward the middle


class Pair(NamedTuple):
    """One player of one season on both lists."""
    season: int
    position: str
    age: int
    log_ratio: float            # log(pick_value(dynasty pick) / pick_value(one-season pick))
    below_top: float = 0.0      # log(CHART_MAX / pick_value(one-season pick)): how far below the top of the scale


@lru_cache(maxsize=1)
def _file() -> Mapping:
    try:
        return json.loads(FIT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


@lru_cache(maxsize=1)
def _curves() -> Mapping[str, Mapping[int, float]]:
    return {position: {int(age): float(m) for age, m in curve.items()}
            for position, curve in _file().get("curves", {}).items()}


def fitted() -> Mapping[str, Mapping[int, float]]:
    """{position: {age: multiplier}} from FIT_PATH (or the held-out curves inside `held_out`); empty (every
    multiplier 1.0) without the file."""
    return _held[-1] if _held else _curves()


@contextmanager
def held_out(season: int):
    """Inside: the curves fitted without `season` (from the JSON's cells), so replay_chart_eval --dynasty judges a
    season on values its own lists did not shape. Not thread-safe: the eval CLI only."""
    found = {pos: {int(a): {int(s): c for s, c in by.items()} for a, by in ages.items()}
             for pos, ages in _file().get("cells", {}).items()}
    _held.append(from_cells(found, skip=season))
    try:
        yield
    finally:
        _held.pop()


_held: list[Mapping[str, Mapping[int, float]]] = []


def multiplier(position: str, age: int | None) -> float:
    """The age multiple on a one-season value (module docstring); 1.0 for an unknown age or a K / DST."""
    return at(fitted().get(position, {}), age)


def knee() -> float:
    """The fitted KNEE of `saturated` (0.0 without the file)."""
    return float(_file().get("knee", 0.0))


def saturated(share: float, multiple: float, bend: float | None = None) -> float:
    """`share` (a value over the top of the scale, CHART_MAX = 1) x `multiple`, never past the top: u = log(1 / share)
    becomes u x exp(-log(multiple) / (u + bend)), so the further below the top, the closer he is paid to share x multiple,
    and one at the top keeps it (module docstring). A multiple at or below 1 is plain share x multiple. `bend`: the knee
    (default the fitted one)."""
    if share <= 0 or multiple <= 0:
        return 0.0
    if multiple <= 1:
        return min(1.0, share * multiple)
    below = -math.log(min(1.0, share))
    bend = knee() if bend is None else bend
    if below + bend <= 0:
        return 1.0
    return math.exp(-below * math.exp(-math.log(multiple) / (below + bend)))


def at(curve: Mapping[int, float], age: int | None) -> float:
    """The curve at `age`, the nearest fitted end outside its span; 1.0 for no age or no curve."""
    if age is None or not curve:
        return 1.0
    return curve[min(max(age, min(curve)), max(curve))]


def isotonic_down(points: Sequence[tuple[float, float]]) -> list[float]:
    """Non-increasing least-squares fit of (value, weight) points in order (pool adjacent violators)."""
    blocks: list[list[float]] = []                       # [mean, weight, count]
    for value, weight in points:
        blocks.append([value, weight, 1.0])
        while len(blocks) > 1 and blocks[-2][0] < blocks[-1][0]:
            (m1, w1, n1), (m2, w2, n2) = blocks.pop(-2), blocks.pop()
            blocks.append([(m1 * w1 + m2 * w2) / (w1 + w2), w1 + w2, n1 + n2])
    return [mean for mean, _, count in blocks for _ in range(int(count))]


def cells(pairs: Iterable[Pair]) -> dict[str, dict[int, dict[int, list[float]]]]:
    """{position: {age: {season: [sum of log ratios, players]}}}: what the curves are fitted on, kept in the JSON so a
    season can be left out without the database (`held_out`)."""
    found: dict[str, dict[int, dict[int, list[float]]]] = defaultdict(lambda: defaultdict(dict))
    for pair in pairs:
        cell = found[pair.position][pair.age].setdefault(pair.season, [0.0, 0.0])
        cell[0] += pair.log_ratio
        cell[1] += 1
    return found


def curves(pairs: Iterable[Pair], skip: int | None = None) -> dict[str, dict[int, float]]:
    """{position: {age: multiplier}} over the ages each position's pairs span (module docstring)."""
    return from_cells(cells(pairs), skip)


def from_cells(found: Mapping[str, Mapping[int, Mapping[int, Sequence[float]]]],
               skip: int | None = None) -> dict[str, dict[int, float]]:
    """The curves from `cells`, without season `skip`."""
    out = {}
    for position, by_age in found.items():
        sums = {age: [sum(c[0] for s, c in seasons.items() if s != skip), sum(c[1] for s, c in seasons.items()
                                                                                if s != skip)]
                for age, seasons in by_age.items()}
        ages = sorted(age for age, (_, n) in sums.items() if n)
        if not ages:
            continue
        for end in (0, -1):                              # a handful of very young (or old) players is not a price
            while len(ages) > 1 and sums[ages[end]][1] < MIN_CELL:
                thin = ages.pop(end)
                sums[ages[end]] = [sums[ages[end]][0] + sums[thin][0], sums[ages[end]][1] + sums[thin][1]]
        smooth = dict(zip(ages, isotonic_down([(sums[a][0] / sums[a][1], sums[a][1]) for a in ages]), strict=True))
        last = smooth[ages[0]]
        for age in range(ages[0], ages[-1] + 1):         # an empty cell inside the span takes the age before it
            last = smooth.get(age, last)
            smooth[age] = last
        out[position] = {age: round(math.exp(smooth[age]), 3) for age in range(ages[0], ages[-1] + 1)}
    return out


def leave_one_out(pairs: Sequence[Pair]) -> dict[int, dict[str, float]]:
    """{season: {"age": RMSE of the log ratio from the curves fitted without it, "flat": from the per-position mean
    without it}} on that season's pairs."""
    report = {}
    for season in sorted({p.season for p in pairs}):
        train, test = [p for p in pairs if p.season != season], [p for p in pairs if p.season == season]
        fit = curves(train)
        flat = {pos: sum(p.log_ratio for p in train if p.position == pos)
                / max(1, sum(p.position == pos for p in train)) for pos in POSITIONS}
        age_err = [math.log(at(fit.get(p.position, {}), p.age)) - p.log_ratio for p in test]
        flat_err = [flat[p.position] - p.log_ratio for p in test]
        report[season] = {name: round(math.sqrt(sum(e * e for e in errs) / len(errs)), 3)
                          for name, errs in (("age", age_err), ("flat", flat_err))}
    return report


def _predicted(pair: Pair, fit: Mapping[str, Mapping[int, float]], bend: float | None) -> float:
    """log of his dynasty value over the top of the scale: `saturated` at `bend`, or (None) the old multiply-then-clip."""
    share, multiple = math.exp(-pair.below_top), at(fit.get(pair.position, {}), pair.age)
    found = min(1.0, share * multiple) if bend is None else saturated(share, multiple, bend)
    return math.log(found)


def tiers(pairs: Sequence[Pair], bend: float | None) -> dict[str, float]:
    """Leave-one-season-out, mean over seasons: RMSE of the log value and Spearman against the dynasty list, over
    everyone and over the list's top TIERS (by its own order), and how many players reach TOP_SHARE of the scale."""
    from services.replay_chart_eval_stats import spearman

    found: dict[str, list[float]] = defaultdict(list)
    for season in sorted({p.season for p in pairs}):
        fit = curves(p for p in pairs if p.season != season)
        test = sorted((p for p in pairs if p.season == season), key=lambda p: p.below_top - p.log_ratio)
        guess = [_predicted(p, fit, bend) for p in test]
        real = [p.log_ratio - p.below_top for p in test]
        found["at_top"].append(sum(g >= math.log(TOP_SHARE) for g in guess))
        for name, n in (("all", len(test)), *((str(t), t) for t in TIERS)):
            found[f"rmse_{name}"].append(math.sqrt(sum((g - r) ** 2 for g, r in zip(guess[:n], real[:n], strict=True))
                                                   / len(real[:n])))
            found[f"rho_{name}"].append(float(spearman(guess[:n], real[:n])))
    return {key: round(sum(v) / len(v), 3) for key, v in found.items()}


def fit_knee(pairs: Sequence[Pair]) -> float:
    """The KNEE_GRID bend with the best leave-one-season-out Spearman over the dynasty list's top KNEE_TIER."""
    return max(KNEE_GRID, key=lambda bend: tiers(pairs, bend)[f"rho_{KNEE_TIER}"])


def season_pairs(data) -> list[Pair]:
    """The pairs of one SeasonData (the dynasty list against the league-scoring one-season list)."""
    from services import replay_superflex
    from services.replay_chart import CHART_MAX, pick_value

    one = replay_superflex.one_qb(data).players
    return [Pair(data.season, one[pid].position, data.age[pid],
                 math.log(pick_value(pick) / pick_value(one[pid].adp)), -math.log(pick_value(one[pid].adp) / CHART_MAX))
            for pid, pick in data.dynasty_adp.items()
            if pid in one and one[pid].adp is not None and one[pid].position in POSITIONS and pid in data.age]


def fit(session, seasons: Sequence[int]) -> dict:
    """The JSON replay_dynasty_age.json holds, from the stored seasons with a dynasty list."""
    from services import replay_pool

    pairs: list[Pair] = []
    for season in seasons:
        data = replay_pool.load_season_data(session, season, "ppr", None, "ppr")
        pairs += season_pairs(data)
        replay_pool.clear_cache()
    if not pairs:
        raise ValueError("No stored season has a dynasty list with known ages: nothing written.")
    errors = leave_one_out(pairs)
    bend = fit_knee(pairs)
    return {"seasons": sorted({p.season for p in pairs}), "players": len(pairs),
            "leave_one_out_rmse": {str(s): e for s, e in errors.items()},
            "knee": bend, "tiers": {"clip": tiers(pairs, None), "saturated": tiers(pairs, bend)},
            "curves": {pos: {str(a): m for a, m in curve.items()} for pos, curve in sorted(curves(pairs).items())},
            "cells": {pos: {str(a): {str(s): [round(c[0], 6), int(c[1])] for s, c in sorted(by.items())}
                            for a, by in sorted(ages.items())} for pos, ages in sorted(cells(pairs).items())}}


def main(argv: list[str] | None = None) -> None:
    from services.replay_data import parse_seasons
    from services.replay_league_size import compact_json
    from services.replay_value_eval import DEFAULT_DB, read_only_copy

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fit", action="store_true", help="measure replay_dynasty_age.json from the stored lists")
    parser.add_argument("--seasons", default="2018-2025")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="the database, read through a read-only copy")
    args = parser.parse_args(argv)
    if not args.fit:
        parser.print_help()
        return
    with read_only_copy(args.db) as session:
        found = fit(session, parse_seasons(args.seasons))
    FIT_PATH.write_text(compact_json(found), encoding="utf-8")
    _file.cache_clear()
    _curves.cache_clear()
    log.info("Wrote %s from %d players, seasons %s", FIT_PATH.name, found["players"], found["seasons"])
    for position, curve in found["curves"].items():
        log.info("%s: %s", position, {a: at({int(k): v for k, v in curve.items()}, a) for a in REPORT_AGES})
    errors = found["leave_one_out_rmse"]
    log.info("Leave-one-season-out RMSE of the log ratio (age curve vs flat): %s", errors)
    log.info("Mean: age %.3f, flat %.3f", *(sum(e[k] for e in errors.values()) / len(errors) for k in ("age", "flat")))
    log.info("Knee %.3f (%.0f picks). Leave-one-season-out by tier, multiply-then-clip vs saturated:", found["knee"],
             found["knee"] * 40)
    for key in found["tiers"]["clip"]:
        log.info("  %-10s %7.3f %7.3f", key, found["tiers"]["clip"][key], found["tiers"]["saturated"][key])


if __name__ == "__main__":
    main()
