"""Replay League form by workload (services/replay_form.py, replay_chart.model_ppg): one box score's touchdowns on an
ordinary workload move a player little, a jump in workload moves him; and a dynasty league's kickers and defenses
are worth next to nothing. Pure: the fitted JSON and the fake season."""
from dataclasses import replace
from types import MappingProxyType

import pytest

from services import replay_chart as chart, replay_dynasty, replay_form as form, replay_values as rv
from services.replay_box import BoxLine
from services.replay_rows import _volume
from tests import replay_fakes as fakes


def test_the_fit_is_present_and_never_lowers_a_player_for_a_big_game():
    for position in ("QB", "RB", "WR", "TE"):
        volume, efficiency = form.weights(position)
        assert 0.0 < volume < 0.5 and 0.0 <= efficiency < 0.5
    assert form.weights("K") is None


def test_a_big_game_on_an_ordinary_workload_moves_a_receiver_far_less_than_before():
    rate = 12.0
    ordinary = form.baseline("WR", rate)                      # the workload his rate already prices
    old = chart.model_ppg(rate, rate, (46.8,), 0.0)
    new = chart.model_ppg(rate, rate, (46.8,), 0.0, (ordinary,), "WR")
    assert new - rate < (old - rate) / 3
    assert new > rate                                         # but a big game never lowers him


def test_a_jump_in_workload_moves_a_back_more_than_the_same_points_on_his_usual_workload():
    rate = 4.0
    usual = form.baseline("RB", rate)
    took_over = form.expected(replace(fakes.fake_season(), box=MappingProxyType(
        {(1, 1): BoxLine(carries=19, targets=2)})), 1, 1, "RB")
    assert took_over > usual + 8
    jump = chart.model_ppg(rate, rate, (16.4,), 0.0, (took_over,), "RB")
    same_points = chart.model_ppg(rate, rate, (16.4,), 0.0, (usual,), "RB")
    assert jump > same_points + 0.2


def test_a_window_with_a_game_without_a_box_line_reads_the_old_form():
    data = fakes.fake_season()
    pid = fakes.player_id("WR", 5)
    weeks = [w for w in range(1, 6) if (pid, w) in data.actual]
    bare = replace(data, box=MappingProxyType({}))
    assert _volume(bare, pid, "WR", weeks) == () and len(_volume(data, pid, "WR", weeks)) == len(weeks)
    assert form.expected(bare, pid, weeks[0], "WR") is None
    assert chart.model_ppg(10.0, 10.0, (16,), 0.0) == pytest.approx(10 + 0.5 / 5 * 6)      # no workload: as before


def test_a_dynasty_leagues_kickers_and_defenses_are_worth_next_to_nothing_and_a_redraft_leagues_are_unchanged():
    data, settings = fakes.fake_season(), fakes.fake_settings()
    league = rv.league_settings(settings)
    plain = rv.knowledge(data, league, 3, settings.end_week).by_id
    dynasty = rv.knowledge(replay_dynasty.view(data), league, 3, settings.end_week).by_id
    kdst = [pid for pid, v in plain.items() if v.position in ("K", "DST")]
    top = chart.pick_value(chart.DYNASTY_KDST_FIRST_PICK)
    assert max(dynasty[pid].chart for pid in kdst) <= top + 0.1 < 5.0
    assert max(plain[pid].chart for pid in kdst) > 3 * top


def test_managers_feelings_still_read_the_box_score_while_the_chart_reads_the_workload():
    """Moods, shops and the panicky / gambler personas read form_chart (the points' gap at FORM_WEIGHT); the chart's
    own form is model_form (replay_form's split), smaller for a big game on an ordinary workload."""
    settings = fakes.fake_settings()
    know = rv.knowledge(fakes.fake_season(), rv.league_settings(settings), 6, settings.end_week)
    moved = [v for v in know.values if v.position in ("RB", "WR", "TE") and v.form_chart != v.model_form]
    assert len(moved) > 20
    assert sum(abs(v.model_form) for v in moved) < sum(abs(v.form_chart) for v in moved)


def test_a_game_without_a_touch_is_zero_workload_not_a_missing_line():
    data = replace(fakes.fake_season(), box=MappingProxyType({(1, 1): BoxLine(), (1, 2): BoxLine(rec_td=1, rec_yds=60)}))
    assert form.expected(data, 1, 1, "WR") == 0.0 and form.expected(data, 1, 2, "WR") == 0.0
    pid = fakes.player_id("WR", 5)
    weeks = [w for w in range(1, 6) if (pid, w) in data.actual]
    zeroed = replace(fakes.fake_season(), box=MappingProxyType({**fakes.fake_season().box, (pid, weeks[0]): BoxLine()}))
    assert _volume(zeroed, pid, "WR", weeks)[0] == 0.0                   # still the workload form, not the old one
    old_blob = replace(data, box=MappingProxyType({(1, 3): BoxLine(pass_yds=250, pass_td=2, carries=3)}))
    assert form.expected(old_blob, 1, 3, "QB") is None                    # attempts never recorded


def test_a_league_with_custom_key_settings_reads_the_old_single_scale_form():
    from services.replay_scoring import ScoringRules
    data = fakes.fake_season()
    pid = fakes.player_id("WR", 5)
    weeks = [w for w in range(1, 6) if (pid, w) in data.actual]
    custom = replace(data, rules=ScoringRules(reception=1.0, pass_td=6.0))
    assert form.expected(custom, pid, weeks[0], "WR") is None and _volume(custom, pid, "WR", weeks) == ()
    assert len(_volume(data, pid, "WR", weeks)) == len(weeks)
