"""Replay League: where a rookie with no place on his class's rookie-draft list goes in a dynasty rookie draft.

FFC has no rookie list for some classes (2024; the live season's is refused as in-season data), and a listed class
leaves some rookies off. A dynasty rookie draft is held a few weeks after the NFL draft, so such a rookie is placed
by his draft capital: `place(position, pick)` is the rookie-list place a rookie taken at that NFL overall pick at
that position usually gets (replay_dynasty_lists.stand_ins puts it on SeasonData.rookie_stand_in;
replay_rookie_draft.rookie_pool orders by it). Never the redraft ADP or a projection: late-August information,
with quarterbacks far too low for a dynasty rookie draft.

Fitted on the classes with both a stored rookie list and cached draft picks (`python -m services.replay_rookie_order
--fit` -> replay_rookie_order.json): per position, every drafted QB / RB / WR / TE rookie of the class at (his NFL
overall pick, his place on the list; a drafted rookie the list leaves out at the list's length + 1, after
everyone on it), made non-decreasing in the pick by isotonic regression (pool adjacent violators) and read by linear
interpolation between the pooled blocks, flat past the ends. The JSON keeps each season's points (`cells`), so
`held_out(season)` refits without one. `evaluate` judges it leave-season-out: the Spearman rank correlation, over
the held-out class's listed drafted rookies, of the list's order against (fit) the stand-in order, (nfl) raw NFL
pick order across positions and (redraft) the redraft-ADP-then-projection order the draft used before.

Fitted on 2018-2023 and 2025 (485 drafted rookies; FFC has no 2024 rookie list): the place at NFL pick 1 / 10 / 32 /
64 / 100 is QB 3.0, 16.8, 20.0, 28.6, 34.3; RB 1.0, 1.1, 5.0, 11.2, 20.3; WR 9.1, 9.1, 14.5, 23.8, 31.3; TE 2.0, 8.6,
14.8, 32.2, 35.6. Leave-one-class-out Spearman against the real list, mean of the seven classes: fit 0.810, raw NFL
order 0.661, redraft 0.764 (the fit is behind the redraft order in 2018 and 2021, ahead in the other five).
"""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse  # noqa: E402
import json
import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from functools import lru_cache
from typing import NamedTuple

log = logging.getLogger(__name__)

FIT_PATH = Path(__file__).with_name("replay_rookie_order.json")
POSITIONS = ("QB", "RB", "WR", "TE")
REPORT_PICKS = (1, 10, 32, 64, 100, 150, 220)


class Point(NamedTuple):
    """One drafted rookie of one class."""
    season: int
    position: str
    pick: int               # NFL overall pick
    place: float            # his place on the class's rookie list (list length + 1 when it leaves him out)


Curve = Sequence[tuple[float, float]]       # (pick, place) knots, picks increasing


@lru_cache(maxsize=1)
def _file() -> Mapping:
    try:
        return json.loads(FIT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _cells() -> dict[str, dict[int, list[tuple[int, float]]]]:
    return {pos: {int(s): [tuple(p) for p in points] for s, points in by.items()}
            for pos, by in _file().get("cells", {}).items()}


@lru_cache(maxsize=1)
def _curves() -> Mapping[str, Curve]:
    return from_cells(_cells())


_held: list[Mapping[str, Curve]] = []


def fitted() -> Mapping[str, Curve]:
    """{position: knots} from FIT_PATH (or the held-out curves inside `held_out`); empty without the file."""
    return _held[-1] if _held else _curves()


@contextmanager
def held_out(season: int):
    """Inside: the curves fitted without `season`. Not thread-safe: the eval only."""
    _held.append(from_cells(_cells(), skip=season))
    try:
        yield
    finally:
        _held.pop()


def place(position: str, pick: int) -> float | None:
    """The usual rookie-list place of a rookie taken at NFL overall `pick` at `position`; None without a curve."""
    curve = fitted().get(position)
    return None if not curve else at(curve, pick)


def at(curve: Curve, pick: float) -> float:
    """The curve at `pick`: linear between knots, the end knot's place outside them."""
    if pick <= curve[0][0]:
        return curve[0][1]
    for (x0, y0), (x1, y1) in zip(curve, curve[1:]):
        if pick <= x1:
            return y0 + (y1 - y0) * (pick - x0) / (x1 - x0)
    return curve[-1][1]


def isotonic_up(values: Sequence[float]) -> list[tuple[float, int, int]]:
    """Non-decreasing least-squares fit of equally weighted values in order: [(block mean, first index, count)]."""
    blocks: list[list[float]] = []                       # [mean, count, first index]
    for index, value in enumerate(values):
        blocks.append([value, 1, index])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            (m1, n1, i1), (m2, n2, _) = blocks.pop(-2), blocks.pop()
            blocks.append([(m1 * n1 + m2 * n2) / (n1 + n2), n1 + n2, i1])
    return [(mean, int(first), int(count)) for mean, count, first in blocks]


def curve(points: Iterable[tuple[int, float]]) -> list[tuple[float, float]]:
    """Knots of the isotonic fit of (pick, place) points: each pooled block at its mean pick."""
    ordered = sorted(points)
    if not ordered:
        return []
    picks = [float(p) for p, _ in ordered]
    knots = [(sum(picks[first:first + count]) / count, round(mean, 2))
             for mean, first, count in isotonic_up([place for _, place in ordered])]
    return [knot for n, knot in enumerate(knots) if n == 0 or knot[0] > knots[n - 1][0]]   # one knot per pick


def from_cells(cells: Mapping[str, Mapping[int, Sequence[tuple[int, float]]]],
               skip: int | None = None) -> dict[str, list[tuple[float, float]]]:
    found = {pos: curve(p for season, points in by.items() if season != skip for p in points)
             for pos, by in cells.items()}
    return {pos: knots for pos, knots in found.items() if knots}


def cells(points: Iterable[Point]) -> dict[str, dict[int, list[tuple[int, float]]]]:
    found: dict[str, dict[int, list[tuple[int, float]]]] = defaultdict(lambda: defaultdict(list))
    for point in points:
        found[point.position][point.season].append((point.pick, point.place))
    return found


# ---------------- the fit and its evaluation (CLI) ----------------

def season_points(data, picks: Mapping[int, int]) -> list[Point]:
    """The drafted rookies of one loaded season (`picks`: player -> NFL overall pick of his class); none when the
    class has no rookie list."""
    listed = sorted(data.rookie_adp, key=lambda pid: (data.rookie_adp[pid], pid))
    if not listed:
        return []
    places = {pid: float(n) for n, pid in enumerate(listed, start=1)}
    return [Point(data.season, data.players[pid].position, picks[pid], places.get(pid, len(listed) + 1.0))
            for pid, years in data.experience.items()
            if years == 0 and pid in picks and pid in data.players and data.players[pid].position in POSITIONS]


def _order_ranks(keys: Mapping[int, tuple]) -> dict[int, float]:
    return {pid: float(n) for n, pid in enumerate(sorted(keys, key=lambda pid: (keys[pid], pid)), start=1)}


def evaluate(seasons: Sequence[tuple]) -> dict[int, dict[str, float]]:
    """{season: {"fit", "nfl", "redraft": Spearman against the list, "players"}} for each held-out class.
    `seasons`: (season, {listed drafted rookie: (position, pick, list ADP, redraft ADP or None, week-1 projection)})."""
    from services.replacement_eval import spearman

    all_cells = cells(Point(season, pos, pick, place) for season, rows, points in seasons for pos, pick, place in points)
    report = {}
    for season, rows, _ in seasons:
        if len(rows) < 3:
            continue
        curves = from_cells(all_cells, skip=season)
        truth = _order_ranks({pid: (row[2],) for pid, row in rows.items()})
        orders = {
            "fit": _order_ranks({pid: (at(curves[pos], pick) if pos in curves else float(pick), pick)
                                 for pid, (pos, pick, *_) in rows.items()}),
            "nfl": _order_ranks({pid: (pick,) for pid, (_, pick, *_) in rows.items()}),
            "redraft": _order_ranks({pid: (adp is None, adp or 0.0, -projection)
                                     for pid, (_, _, _, adp, projection) in rows.items()}),
        }
        ids = sorted(rows)
        report[season] = {name: round(spearman([truth[p] for p in ids], [order[p] for p in ids]), 3)
                          for name, order in orders.items()} | {"players": len(ids)}
    return report


def collect(session, seasons: Sequence[int]) -> list[tuple]:
    """Per stored class with a rookie list: (season, the evaluation rows, its fit points as (position, pick, place))."""
    from sqlalchemy import select

    from database.models import Player
    from services import replay_pool
    from services.sim_draft_picks import cached_draft_order

    gsis = dict(session.execute(select(Player.gsis_id, Player.id).where(Player.gsis_id.is_not(None))).all())
    found = []
    for season in seasons:
        try:
            data = replay_pool.load_season_data(session, season, "ppr", None, "ppr")
        except Exception as exc:                        # a season not prepared: left out, said so
            log.warning("%s: not loaded (%s)", season, type(exc).__name__)
            continue
        picks = {gsis[code]: pick for code, pick in cached_draft_order(season).items() if code in gsis}
        points = season_points(data, picks)
        rows = {pid: (data.players[pid].position, picks[pid], data.rookie_adp[pid], data.players[pid].adp,
                      data.projection(pid, 1))
                for pid in data.rookie_adp if pid in picks and data.players[pid].position in POSITIONS
                and data.experience.get(pid) == 0}
        if points:
            found.append((season, rows, [(p.position, p.pick, p.place) for p in points]))
        replay_pool.clear_cache()
    return found


def fit(session, seasons: Sequence[int]) -> dict:
    """The JSON replay_rookie_order.json holds."""
    found = collect(session, seasons)
    if not found:
        raise ValueError("No stored class has both a rookie list and cached draft picks: nothing written.")
    points = [Point(season, pos, pick, place) for season, _, pts in found for pos, pick, place in pts]
    report = evaluate(found)
    if not report:
        raise ValueError("No class has enough listed rookies to be scored held out: nothing written.")
    return {"seasons": [season for season, _, _ in found], "rookies": len(points),
            "leave_one_out_spearman": {str(s): r for s, r in report.items()},
            "mean": {name: round(sum(r[name] for r in report.values()) / len(report), 3)
                     for name in ("fit", "nfl", "redraft")},
            "curves": {pos: [list(k) for k in knots] for pos, knots in sorted(from_cells(cells(points)).items())},
            "cells": {pos: {str(s): sorted([p, pl] for p, pl in pts) for s, pts in sorted(by.items())}
                      for pos, by in sorted(cells(points).items())}}


def main(argv: list[str] | None = None) -> None:
    from services.replay_data import parse_seasons
    from services.replay_value_eval import DEFAULT_DB, read_only_copy

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fit", action="store_true", help="measure replay_rookie_order.json from the stored lists")
    parser.add_argument("--seasons", default="2018-2025")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="the database, read through a read-only copy")
    args = parser.parse_args(argv)
    if not args.fit:
        parser.print_help()
        return
    with read_only_copy(args.db) as session:
        found = fit(session, parse_seasons(args.seasons))
    FIT_PATH.write_text(json.dumps(found, separators=(",", ":")) + "\n", encoding="utf-8")
    _file.cache_clear()
    _curves.cache_clear()
    log.info("Wrote %s from %d rookies, classes %s", FIT_PATH.name, found["rookies"], found["seasons"])
    for position, knots in found["curves"].items():
        log.info("%s: %s", position, {p: round(at(knots, p), 1) for p in REPORT_PICKS})
    log.info("Leave-one-class-out Spearman against the list: %s", found["leave_one_out_spearman"])
    log.info("Mean: %s", found["mean"])


if __name__ == "__main__":
    main()
