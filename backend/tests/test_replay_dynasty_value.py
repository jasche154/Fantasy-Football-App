"""Replay League dynasty values (services/replay_dynasty_value.py): the one-season chart x the market's age multiple,
floored at a fresh rookie pick's price, for dynasty leagues only; and the age fields the views send. Pure: the fake
season with ages and draft capital set here."""
from dataclasses import replace
from types import MappingProxyType

import pytest

from services import (replay_dynasty, replay_dynasty_age, replay_dynasty_value, replay_picks, replay_picks_fit,
                      replay_values as rv, replay_views)
from services.replay_chart import CHART_MAX
from tests import replay_fakes as fakes

BASE = fakes.fake_season()
LEAGUE = rv.league_settings(fakes.fake_settings())
END = 17
YOUNG, OLD = fakes.player_id("WR", 20), fakes.player_id("WR", 21)      # neighbours on the one-season list
ROOKIE = fakes.player_id("WR", 60)                                      # a deep receiver: worth less than his pick
FIRST_PICK = replay_picks_fit.at(replay_picks.curve(), 1.0)


def _aged(data=BASE, rookie: tuple[float, int] | None = (1.0, 0)):
    return replace(data, age=MappingProxyType({YOUNG: 22, OLD: 32, ROOKIE: 21}),
                   experience=MappingProxyType({**data.experience, ROOKIE: 0 if rookie is None or rookie[1] == 0 else 1}),
                   rookie_pick=MappingProxyType({ROOKIE: rookie} if rookie else {}))


def _charts(data, week: int = 1) -> dict[int, rv.ReplayValue]:
    return rv.knowledge(data, LEAGUE, week, END).by_id


def test_age_pays_on_top_of_the_one_season_chart_in_a_dynasty_league():
    data = _aged()
    plain, dynasty = _charts(data), _charts(replay_dynasty.view(data))

    for pid, age in ((YOUNG, 22), (OLD, 32)):
        expected = min(CHART_MAX, plain[pid].healthy_chart * replay_dynasty_age.multiplier("WR", age))
        assert dynasty[pid].healthy_chart == pytest.approx(expected, abs=0.2)
    assert replay_dynasty_age.multiplier("WR", 22) > 1 > replay_dynasty_age.multiplier("WR", 32)
    assert dynasty[YOUNG].chart / dynasty[OLD].chart > plain[YOUNG].chart / plain[OLD].chart
    assert dynasty[YOUNG].pre_chart > plain[YOUNG].pre_chart and dynasty[OLD].pre_chart < plain[OLD].pre_chart


def test_a_season_without_a_dynasty_list_still_pays_for_age_and_keeps_its_adp():
    data = _aged()
    view = replay_dynasty.view(data)

    assert not data.dynasty_adp and view.dynasty and not data.dynasty
    assert {pid: p.adp for pid, p in view.players.items()} == {pid: p.adp for pid, p in data.players.items()}
    assert _charts(view)[YOUNG].chart > _charts(data)[YOUNG].chart


def test_a_dynasty_list_moves_the_draft_board_but_the_chart_stays_on_the_one_season_list():
    listed = {YOUNG: 1.0, OLD: 2.0}
    data = replace(_aged(), dynasty_adp=MappingProxyType(listed))
    view = replay_dynasty.view(data)
    plain, dynasty = _charts(data), _charts(view)

    assert view.players[YOUNG].adp == 1.0 != data.players[YOUNG].adp              # the CPU draft follows the board
    expected = min(CHART_MAX, plain[OLD].healthy_chart * replay_dynasty_age.multiplier("WR", 32))
    assert dynasty[OLD].healthy_chart == pytest.approx(expected, abs=0.2)
    assert replay_dynasty.redraft(view.as_of(3)).players[YOUNG].adp == data.players[YOUNG].adp


def test_a_fresh_high_rookie_pick_is_worth_his_slot_and_it_fades_as_he_plays():
    data = _aged()
    view = replay_dynasty.view(data)
    plain = _charts(data)[ROOKIE].healthy_chart
    assert plain < FIRST_PICK / 2                                               # the floor is what lifts him

    assert _charts(view, 1)[ROOKIE].healthy_chart == pytest.approx(FIRST_PICK, abs=0.2)
    assert _charts(view, 0)[ROOKIE].pre_chart == pytest.approx(FIRST_PICK, abs=0.2)
    week = 9
    played = sum(1 for pid, w in data.actual if pid == ROOKIE and w < week)
    assert played > 0
    assert _charts(view, week)[ROOKIE].healthy_chart == pytest.approx(
        max(FIRST_PICK * (1 - played / replay_dynasty_value.FLOOR_GAMES), plain), abs=1.0)


def test_a_second_year_player_keeps_what_is_left_of_his_draft_capital_and_a_third_year_none():
    second = replay_dynasty.view(_aged(rookie=(1.0, 17)))
    assert _charts(second)[ROOKIE].healthy_chart == pytest.approx(FIRST_PICK / 2, abs=0.2)
    assert replay_dynasty_value.floors(replay_dynasty.view(_aged(rookie=(1.0, 40)))) == {ROOKIE: 0.0}
    assert replay_dynasty_value.floors(_aged()) == {}                           # not a dynasty league


@pytest.mark.parametrize("mode", ["redraft", "keeper"])
def test_redraft_and_keeper_leagues_are_untouched(mode):
    data = _aged()
    league = replay_dynasty.for_league(data, fakes.fake_settings(mode=mode))

    assert league is data
    before = {pid: (v.chart, v.pre_chart, v.age) for pid, v in _charts(BASE).items()}
    assert {pid: (v.chart, v.pre_chart, v.age) for pid, v in _charts(league).items()} == before


def test_the_views_send_age_and_experience_in_a_dynasty_league_only():
    data = _aged()
    dynasty = replay_views.player_ref(_charts(replay_dynasty.view(data))[ROOKIE])
    plain = replay_views.player_ref(_charts(data)[ROOKIE])

    assert (dynasty["age"], dynasty["experience"]) == (21, 0)
    assert (plain["age"], plain["experience"]) == (None, None)
    assert replay_views.player_ref(_charts(replay_dynasty.view(data))[fakes.player_id("QB", 1)])["age"] is None


@pytest.mark.parametrize("week", [1, 6])
def test_no_hindsight(week):
    data = _aged()
    changed = fakes.future_changed(data, week)
    mine, theirs = _charts(replay_dynasty.view(data), week), _charts(replay_dynasty.view(changed), week)

    assert {pid: (v.chart, v.age) for pid, v in mine.items()} == {pid: (v.chart, v.age) for pid, v in theirs.items()}
