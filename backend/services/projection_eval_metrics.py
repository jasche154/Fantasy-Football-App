"""Accuracy measures for comparing projection sources on the same player-weeks (pure, no DB).

A scored row is (group, app, prediction, actual): group is (position, week), app the app's own
if-active projection for that player-week (used to pick the close calls), prediction the source's
number (points, or minus a rank so that higher still means better).

- `errors`: n, RMSE, MAE and bias (mean prediction minus actual).
- `rank_corr`: Spearman correlation within each position-week, averaged weighted by group size
  (only the order inside a week and position matters, so sources on other scales compare fairly).
- `pair_accuracy`: start/sit calls. Every two players at one position in one week whose app
  projections are within PAIR_WINDOW points: how often the source ranks the one who scored more
  higher (a tie in the source counts half; pairs that scored the same are skipped).
"""
from collections import defaultdict
from collections.abc import Hashable, Sequence
from math import sqrt
from typing import NamedTuple

PAIR_WINDOW = 3.0       # points: app projections this close are a real start/sit choice
MIN_GROUP = 5           # players in a position-week before its rank correlation counts


class Scored(NamedTuple):
    group: Hashable
    app: float
    prediction: float
    actual: float


def errors(rows: Sequence[Scored]) -> dict:
    if not rows:
        return {"n": 0}
    diffs = [r.prediction - r.actual for r in rows]
    return {"n": len(rows), "rmse": round(sqrt(sum(d * d for d in diffs) / len(diffs)), 2),
            "mae": round(sum(abs(d) for d in diffs) / len(diffs), 2),
            "bias": round(sum(diffs) / len(diffs), 2)}


def _ranks(values: Sequence[float]) -> list[float]:
    """1-based ranks, ties sharing their average rank."""
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start
        while end + 1 < len(order) and values[order[end + 1]] == values[order[start]]:
            end += 1
        for i in order[start:end + 1]:
            ranks[i] = (start + end) / 2 + 1
        start = end + 1
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Rank correlation, or None when either side has no spread."""
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    sxx, syy = sum((a - mx) ** 2 for a in rx), sum((b - my) ** 2 for b in ry)
    return sxy / sqrt(sxx * syy) if sxx and syy else None


def _groups(rows: Sequence[Scored]) -> dict[Hashable, list[Scored]]:
    grouped: dict[Hashable, list[Scored]] = defaultdict(list)
    for row in rows:
        grouped[row.group].append(row)
    return grouped


def rank_corr(rows: Sequence[Scored]) -> float | None:
    total, weight = 0.0, 0
    for members in _groups(rows).values():
        if len(members) < MIN_GROUP:
            continue
        rho = spearman([r.prediction for r in members], [r.actual for r in members])
        if rho is not None:
            total += rho * len(members)
            weight += len(members)
    return round(total / weight, 3) if weight else None


def pair_accuracy(rows: Sequence[Scored], window: float = PAIR_WINDOW) -> tuple[int, float | None]:
    """(pairs, share of them the source called right)."""
    pairs, right = 0, 0.0
    for members in _groups(rows).values():
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                if abs(a.app - b.app) > window or a.actual == b.actual:
                    continue
                pairs += 1
                if a.prediction == b.prediction:
                    right += 0.5
                else:
                    right += (a.prediction > b.prediction) == (a.actual > b.actual)
    return pairs, (round(right / pairs, 3) if pairs else None)


def scorecard(rows: Sequence[Scored]) -> dict:
    """errors + rank_corr + pair accuracy for one source's rows."""
    pairs, accuracy = pair_accuracy(rows)
    return {**errors(rows), "rank_corr": rank_corr(rows), "pairs": pairs, "pair_accuracy": accuracy}
