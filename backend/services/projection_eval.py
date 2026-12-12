"""Score saved weekly projections against what actually happened.

Run from backend/:
    python -m services.projection_eval --season 2026 --scoring ppr

Reads projection_history (written every time Week X rankings are built before kickoff) and
the box scores loaded by populate_stats. For player-weeks the player played, it reports the
mean absolute error of the blended if-active projection and of each source alone, on the
games that source covered (with the blend's error on the same games, for a fair comparison).

`suggested_weights` is inverse-MSE weighting across sources: a starting point for learning
the blend from results as weeks accumulate. It is reported, never applied automatically.

`compare_sources` (printed by the CLI after the JSON) scores each source against the blend on the
same fantasy-relevant player-weeks (weight_learning.RELEVANT_RANKS), overall and by position:
RMSE, bias, Spearman rank correlation within position-week and start/sit pair accuracy
(services/projection_eval_metrics.py).
"""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse  # noqa: E402
import json
import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping
from statistics import mean

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models import PlayerStatsWeekly, ProjectionHistory, PlayerSnapCountsWeekly
from services import rankings_store, score_ranges
from services.projection_eval_metrics import Scored, scorecard
from services.scoring import POINTS_PER_RECEPTION

log = logging.getLogger(__name__)
MIN_ROWS = 30          # per source, before a weight is suggested


def actual_points(session: Session, season: int, scoring: str) -> dict[tuple[int, int], float]:
    """{(player_id, week): fantasy points} in the given scoring, regular season."""
    per_catch = POINTS_PER_RECEPTION[scoring]
    rows = session.execute(select(
        PlayerStatsWeekly.player_id, PlayerStatsWeekly.week, PlayerStatsWeekly.fantasy_points,
        PlayerStatsWeekly.receptions).where(
        PlayerStatsWeekly.season == season, PlayerStatsWeekly.season_type == "REG"))
    actual = {(pid, week): (points or 0.0) + per_catch * (catches or 0) for pid, week, points, catches in rows}
    # Took offensive snaps but no stat line: he played and scored 0 (leaving these out hides busts).
    snaps = session.execute(select(PlayerSnapCountsWeekly.player_id, PlayerSnapCountsWeekly.week).where(
        PlayerSnapCountsWeekly.season == season, PlayerSnapCountsWeekly.offense_snaps > 0,
        PlayerSnapCountsWeekly.player_id.is_not(None)))
    for pid, week in snaps:
        actual.setdefault((pid, week), 0.0)
    return actual


def evaluate(rows: Iterable[ProjectionHistory], actuals: Mapping[tuple[int, int], float]) -> dict:
    blend_errors: list[float] = []
    by_source: dict[str, list[tuple[float, float]]] = defaultdict(list)   # (source error, blend error)
    by_position: dict[str, list[float]] = defaultdict(list)
    signed: dict[str, list[float]] = defaultdict(list)        # projection minus actual
    below, above, ranged = 0, 0, 0
    weeks: set[int] = set()
    for row in rows:
        actual = actuals.get((row.player_id, row.week))
        if actual is None:
            continue                                   # didn't play (or stats not loaded yet)
        weeks.add(row.week)
        blend_error = abs(row.if_active - actual)
        blend_errors.append(blend_error)
        by_position[row.position].append(blend_error)
        signed[row.position].append(row.if_active - actual)
        # Scored against today's ranges: rows saved before a refit hold stale floors and ceilings.
        # shortcut: no TD-share/aDOT shape (not stored), so a player's own spread is ignored.
        quantiles = score_ranges.player_quantiles(row.position, row.if_active) if row.play_prob >= 1 else None
        if quantiles:
            ranged += 1
            below += actual < quantiles[score_ranges.FLOOR_INDEX]
            above += actual > quantiles[score_ranges.CEILING_INDEX]
        for source, points in json.loads(row.sources).items():
            by_source[source].append((abs(points - actual), blend_error))
    sources = {name: {"n": len(pairs), "mae": round(mean(e for e, _ in pairs), 2),
                      "blend_mae_same_games": round(mean(b for _, b in pairs), 2)}
               for name, pairs in sorted(by_source.items())}
    inverse = {name: 1 / mean(e * e for e, _ in pairs) for name, pairs in by_source.items()
               if len(pairs) >= MIN_ROWS and any(e for e, _ in pairs)}
    total = sum(inverse.values())
    return {
        "weeks": sorted(weeks), "n": len(blend_errors),
        "blend_mae": round(mean(blend_errors), 2) if blend_errors else None,
        "by_position": {p: round(mean(e), 2) for p, e in sorted(by_position.items())},
        "bias_by_position": {p: round(mean(e), 2) for p, e in sorted(signed.items())},
        # Floors and ceilings are the 10th/90th percentiles, so about 10% should land outside each.
        "range": {"n": ranged, "below_floor": round(below / ranged, 3) if ranged else None,
                  "above_ceiling": round(above / ranged, 3) if ranged else None},
        "sources": sources,
        "suggested_weights": {name: round(v / total, 3) for name, v in sorted(inverse.items())} if total else {},
    }


def _relevant(rows: Iterable[ProjectionHistory], actuals: Mapping[tuple[int, int], float]
              ) -> list[tuple[ProjectionHistory, dict[str, float], float]]:
    """(row, sources, actual) for the top RELEVANT_RANKS projections of each position-week who played."""
    from services.weight_learning import RELEVANT_RANKS   # imported here: weight_learning imports this module

    by_week: dict[tuple[str, int], list[ProjectionHistory]] = defaultdict(list)
    for row in rows:
        by_week[(row.position, row.week)].append(row)
    kept = []
    for (position, _), group in sorted(by_week.items()):
        for row in sorted(group, key=lambda r: -r.if_active)[:RELEVANT_RANKS.get(position, 0)]:
            actual = actuals.get((row.player_id, row.week))
            if actual is not None:
                kept.append((row, json.loads(row.sources), actual))
    return kept


def _card(entries: list[tuple[ProjectionHistory, dict[str, float], float]], source: str | None) -> dict:
    """Scorecard of one source (None: the blend's if-active projection) on these rows."""
    return scorecard([Scored((row.position, row.week), row.if_active,
                             row.if_active if source is None else sources[source], actual)
                      for row, sources, actual in entries])


def compare_sources(rows: Iterable[ProjectionHistory], actuals: Mapping[tuple[int, int], float]) -> dict:
    """Each source next to the blend on the rows it covers, overall and by position."""
    entries = _relevant(rows, actuals)
    report: dict = {"n": len(entries), "blend": _card(entries, None), "sources": {}}
    for name in sorted({s for _, sources, _ in entries for s in sources}):
        mine = [e for e in entries if name in e[1]]
        positions = {pos: [e for e in mine if e[0].position == pos] for pos in sorted({e[0].position for e in mine})}
        report["sources"][name] = {
            "source": _card(mine, name), "blend": _card(mine, None),
            "by_position": {pos: {"source": _card(sub, name), "blend": _card(sub, None)} for pos, sub in positions.items()}}
    return report


def describe_comparison(report: dict) -> str:
    """A plain table: source vs blend (in brackets) on the same rows."""
    def line(label: str, source: dict, blend: dict) -> str:
        return (f"{label:22} {source['n']:5}  RMSE {source.get('rmse')} ({blend.get('rmse')})  "
                f"bias {source.get('bias')} ({blend.get('bias')})  "
                f"rank corr {source.get('rank_corr')} ({blend.get('rank_corr')})  "
                f"pairs {source.get('pair_accuracy')} ({blend.get('pair_accuracy')}, n={source.get('pairs')})")

    lines = [f"Fantasy-relevant player-weeks: {report['n']} (source, then the blend on the same rows)",
             line("blend", report["blend"], report["blend"])]
    for name, entry in report["sources"].items():
        lines.append(line(name, entry["source"], entry["blend"]))
        lines += [line(f"  {pos}", cards["source"], cards["blend"]) for pos, cards in entry["by_position"].items()]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    from database.db import engine

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--season", type=int, required=True)
    parser.add_argument("--scoring", choices=sorted(POINTS_PER_RECEPTION), default="ppr")
    args = parser.parse_args(argv)
    with Session(engine) as session:
        rows = rankings_store.history(session, args.season, args.scoring)
        actuals = actual_points(session, args.season, args.scoring)
    report = evaluate(rows, actuals)
    if not report["n"]:
        log.info("No scored projections yet: build Week X rankings before kickoff, then load that week's stats.")
        return
    log.info(json.dumps(report, indent=2))
    log.info(describe_comparison(compare_sources(rows, actuals)))


if __name__ == "__main__":
    main()
