"""The saturating dynasty lift pinned to its formula, and replay_chart._times, which moves a dynasty season's frozen
bye bump and opportunity shocks the same way (a one-season league keeps the clip)."""
import math
from dataclasses import replace

import pytest

from services import replay_chart, replay_dynasty, replay_dynasty_age
from services.replay_chart import CHART_MAX
from tests import replay_fakes as fakes

BASE = fakes.fake_season()


def test_the_saturated_multiple_is_the_documented_formula():
    """u = log(1 / share) becomes u x exp(-log(multiple) / (u + bend)): a hand-computed point with its own bend."""
    below = math.log(2)
    expected = math.exp(-below * math.exp(-math.log(2.0) / (below + 0.2)))

    assert replay_dynasty_age.saturated(0.5, 2.0, 0.2) == pytest.approx(expected)
    assert replay_dynasty_age.saturated(0.5, 2.0, 0.2) != pytest.approx(replay_dynasty_age.saturated(0.5, 2.0, 0.0))


def test_a_move_near_the_top_bends_in_a_dynasty_season_and_clips_in_a_one_season_league():
    dynasty = replay_dynasty.view(BASE)
    assert dynasty.dynasty and not BASE.dynasty

    lifted = [replay_chart._times(dynasty, value, 1.2) for value in (900.0, 950.0, 990.0)]

    assert all(a < b < CHART_MAX for a, b in zip(lifted, lifted[1:], strict=False))      # in order, nobody at the top
    assert lifted[-1] > 990.0                                                               # and still a move up
    assert replay_chart._times(dynasty, 0.0, 1.2) == 0.0
    assert replay_chart._times(dynasty, 400.0, 0.5) == pytest.approx(200.0)                 # a move down is plain
    assert [replay_chart._times(BASE, value, 1.2) for value in (500.0, 900.0, 990.0)] == [600.0, CHART_MAX, CHART_MAX]
    assert replay_chart._times(replace(BASE, dynasty=False), 990.0, 1.2) == CHART_MAX
