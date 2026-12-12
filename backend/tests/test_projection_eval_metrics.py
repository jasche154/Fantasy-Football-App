import json

import pytest

from database.models import ProjectionHistory
from services import projection_eval
from services.projection_eval_metrics import Scored, errors, pair_accuracy, rank_corr, scorecard, spearman


def test_errors_report_rmse_mae_and_signed_bias():
    rows = [Scored("g", 0, 10.0, 7.0), Scored("g", 0, 5.0, 6.0)]
    assert errors(rows) == {"n": 2, "rmse": 2.24, "mae": 2.0, "bias": 1.0}
    assert errors([]) == {"n": 0}


def test_spearman_handles_ties_and_flat_input():
    assert spearman([1, 2, 3], [10, 20, 30]) == pytest.approx(1.0)
    assert spearman([1, 2, 3], [30, 20, 10]) == pytest.approx(-1.0)
    assert spearman([1, 1, 2], [5, 6, 7]) == pytest.approx(0.866, abs=1e-3)   # tied pair shares rank 1.5
    assert spearman([4, 4, 4], [1, 2, 3]) is None


def test_rank_corr_is_within_group_and_skips_small_groups():
    # Perfect order inside each group, though group b is on another scale: still 1.0.
    a = [Scored("a", 0, p, p * 2) for p in range(5)]
    b = [Scored("b", 0, p * 100, p) for p in range(5)]
    tiny = [Scored("c", 0, p, -p) for p in range(3)]        # fewer than MIN_GROUP: ignored
    assert rank_corr(a + b + tiny) == 1.0
    assert rank_corr(tiny) is None


def test_pair_accuracy_counts_close_calls_only():
    rows = [Scored("g", 10.0, 12.0, 20.0),       # source says this one, and he scored more
            Scored("g", 11.0, 9.0, 5.0),
            Scored("g", 20.0, 1.0, 30.0),        # app 9+ points apart from both: not a close call
            Scored("h", 10.0, 7.0, 8.0), Scored("h", 10.5, 7.0, 9.0),      # source tie: half
            Scored("k", 10.0, 1.0, 4.0), Scored("k", 10.0, 2.0, 4.0)]      # same score: skipped
    assert pair_accuracy(rows) == (2, 0.75)
    assert pair_accuracy(rows, window=0.1) == (0, None)
    assert scorecard(rows)["pairs"] == 2


def _row(pid, week, if_active, sources, position="QB"):
    return ProjectionHistory(season=2026, week=week, scoring="ppr", player_id=pid, position=position,
                             projection=if_active, if_active=if_active, play_prob=1.0, floor=None, ceiling=None,
                             sources=json.dumps(sources))


def test_compare_sources_scores_relevant_players_on_shared_rows():
    # 25 QBs: only the top 24 by projection count (weight_learning.RELEVANT_RANKS).
    rows = [_row(i, 3, 30.0 - i, {"espn": 30.0 - i, **({"model": 20.0} if i % 2 else {})}) for i in range(25)]
    actuals = {(i, 3): 30.0 - i for i in range(25)}
    del actuals[(0, 3)]                                        # didn't play
    report = projection_eval.compare_sources(rows, actuals)
    assert report["n"] == 23                                   # 24 relevant, one did not play
    espn, model = report["sources"]["espn"], report["sources"]["model"]
    assert espn["source"]["n"] == espn["blend"]["n"] == 23 and espn["source"]["rmse"] == 0.0
    assert model["source"]["n"] == model["blend"]["n"] == 12   # odd ids 1..23
    assert model["source"]["rank_corr"] is None and model["blend"]["rank_corr"] == 1.0   # flat model: no order
    assert set(model["by_position"]) == {"QB"}
    assert "espn" in projection_eval.describe_comparison(report)
