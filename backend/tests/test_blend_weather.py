"""Wind on the outside sources of the weekly blend (services/blend_weather.py)."""
import numpy as np
import pytest

from services import blend_weather as bw
from services.game_features import Conditions
from services.projection_factors import PASS_SHARE
from services.weekly_adjust import Step

WINDY = Conditions(False, 30.0, 25.0)                 # 15 mph over 10, capped at 10
CALM = Conditions(False, 60.0, 6.0)


@pytest.fixture
def fitted(monkeypatch):
    monkeypatch.setattr(bw, "coefficient", lambda: -0.15)


def test_the_factor_lowers_passing_positions_in_wind_only(fitted):
    assert bw.factor("WR", WINDY) == pytest.approx(1 - 0.15 * PASS_SHARE["WR"])
    assert bw.factor("QB", WINDY) == pytest.approx(1 - 0.15 * PASS_SHARE["QB"])
    assert bw.factor("RB", WINDY) == bw.factor("K", WINDY) == bw.factor("WR", CALM) == 1.0
    assert bw.factor("WR", Conditions(True, None, None)) == 1.0
    forecast = Conditions(False, 30.0, 25.0, forecast=True)
    assert bw.factor("WR", forecast) == pytest.approx(1 - 0.15 * PASS_SHARE["WR"] * 0.7)


def test_the_factor_is_bounded_and_never_raises(monkeypatch):
    monkeypatch.setattr(bw, "coefficient", lambda: -5.0)
    assert bw.factor("TE", WINDY) == bw.FACTOR_FLOOR
    monkeypatch.setattr(bw, "coefficient", lambda: 0.4)
    assert bw.factor("TE", WINDY) == 1.0


def test_only_the_espn_sleeper_and_expert_share_moves(fitted):
    shares = {"vegas_props": 0.4, "espn": 0.2, "sleeper": 0.1, "yahoo_consensus": 0.1, "josh_hayden": 0.1, "model": 0.1}
    f = bw.factor("WR", WINDY)
    assert bw.applied("WR", WINDY, shares) == pytest.approx(1 + 0.5 * (f - 1))
    assert bw.applied("WR", WINDY, {"vegas_props": 0.6, "model": 0.4}) == 1.0


def test_the_explanation_gets_a_wind_step_after_the_blend_and_rows_a_short_note(fitted):
    steps = (Step("Matchup", "", ""), Step("Source blend", "12.0", ""), Step("Projection", "11.0", ""))
    out = bw.with_step(steps, 0.94, WINDY)
    assert [s.label for s in out] == ["Matchup", "Source blend", "Wind", "Projection"]
    assert out[2].value == "x0.94" and "25 mph game-day wind" in out[2].detail
    assert bw.with_step(steps, 1.0, CALM) == steps
    assert bw.describe(WINDY) == "25 mph wind, 30°F"
    assert bw.describe(CALM) is None and bw.describe(Conditions(True, None, None)) is None
    assert bw.describe(Conditions(False, 20.0, 5.0)) == "5 mph wind, 20°F"   # freezing alone is notable
    assert bw.describe(Conditions(False, 70.0, 12.0)) is None                 # a breeze is not


def test_the_fit_recovers_a_shared_passing_drop_and_scores_windy_games_held_out():
    rng = np.random.default_rng(5)
    rows = []
    for season in (2022, 2023, 2024):
        for pos in ("QB", "WR", "TE", "RB"):
            for _ in range(800):
                wind = float(rng.uniform(0, 30))
                w = Conditions(False, 60.0, wind).wind_over / 10
                proj = float(rng.uniform(4, 20))
                actual = proj * (1 - 0.2 * PASS_SHARE.get(pos, 0.0) * w) + float(rng.normal(0, 2))
                rows.append({"season": season, "pos": pos, "proj": proj, "actual": actual, "wind": wind, "w": w})
    assert bw.fit(rows)[-1] == pytest.approx(-0.2, abs=0.03)
    report = bw.leave_season_out(rows)
    assert report["windy"]["rmse_with"] < report["windy"]["rmse_without"]
    assert report["calm"]["rmse_with"] <= report["calm"]["rmse_without"] + 0.01
    assert report["RB"]["rmse_with"] == pytest.approx(report["RB"]["rmse_without"], abs=0.01)
