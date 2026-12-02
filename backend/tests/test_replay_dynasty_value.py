"""Replay League dynasty values (services/replay_dynasty_value.py): the one-season chart x the market's age multiple,
floored at a fresh rookie pick's price, for dynasty leagues only; and the age fields the views send. Pure: the fake
season with ages and draft capital set here. The age lift is the live value the dynasty anchor blends with
(replay_dynasty_anchor, tests/test_replay_dynasty_anchor.py): tests of the lift itself read it `unanchored`."""
from dataclasses import replace
from types import MappingProxyType

import pytest

from services import (replay_dynasty, replay_dynasty_age, replay_dynasty_anchor, replay_dynasty_value, replay_picks,
                      replay_picks_fit, replay_values as rv, replay_views)
from services.replay_chart import CHART_MAX
from services.replay_pool import Injury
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


@pytest.fixture
def unanchored():
    with replay_dynasty_anchor.unanchored():
        yield


def test_age_pays_on_top_of_the_one_season_chart_in_a_dynasty_league(unanchored):
    data = _aged()
    plain, dynasty = _charts(data), _charts(replay_dynasty.view(data))

    for pid, age in ((YOUNG, 22), (OLD, 32)):
        expected = CHART_MAX * replay_dynasty_age.saturated(plain[pid].healthy_chart / CHART_MAX,
                                                            replay_dynasty_age.multiplier("WR", age))
        assert dynasty[pid].healthy_chart == pytest.approx(expected, abs=0.2)
    assert replay_dynasty_age.multiplier("WR", 22) > 1 > replay_dynasty_age.multiplier("WR", 32)
    assert dynasty[YOUNG].chart / dynasty[OLD].chart > plain[YOUNG].chart / plain[OLD].chart
    assert dynasty[YOUNG].pre_chart > plain[YOUNG].pre_chart and dynasty[OLD].pre_chart < plain[OLD].pre_chart


def test_the_age_multiple_saturates_below_the_top_of_the_scale():
    knee = replay_dynasty_age.knee()
    assert knee > 0
    paid = [replay_dynasty_age.saturated(share, 2.0) / share for share in (0.9, 0.5, 0.1, 0.01, 1e-4)]
    assert all(1.0 < a < b < 2.0 for a, b in zip(paid, paid[1:]))                     # the multiple, further from the top
    assert replay_dynasty_age.saturated(0.5, 0.8) == 0.4                               # a discount is a plain multiple
    assert replay_dynasty_age.saturated(1.0, 3.0) == 1.0                               # the top keeps the top
    shares = [0.80 + 0.01 * n for n in range(20)]
    lifted = [replay_dynasty_age.saturated(share, 3.0) for share in shares]
    assert all(a < b < 1.0 for a, b in zip(lifted, lifted[1:]))                         # order kept, nobody at the top


def test_young_stars_keep_their_order_and_never_tie_at_the_top_of_the_scale(unanchored):
    stars = [fakes.player_id("WR", n) for n in range(1, 6)] + [fakes.player_id("RB", n) for n in range(1, 6)]
    data = replace(BASE, age=MappingProxyType({pid: 21 for pid in stars}))
    plain, dynasty = _charts(data), _charts(replay_dynasty.view(data))

    for position in ("WR", "RB"):
        group = [pid for pid in stars if dynasty[pid].position == position]
        assert sorted(group, key=lambda pid: -plain[pid].chart) == sorted(group, key=lambda pid: -dynasty[pid].chart)
    tops = [dynasty[pid].chart for pid in stars if plain[pid].chart < CHART_MAX]
    assert max(tops) < CHART_MAX and len(set(tops)) == len(tops)
    assert all(dynasty[pid].chart >= plain[pid].chart for pid in stars)


def test_a_season_without_a_dynasty_list_still_pays_for_age_and_keeps_its_adp():
    data = _aged()
    view = replay_dynasty.view(data)

    assert not data.dynasty_adp and view.dynasty and not data.dynasty
    assert {pid: p.adp for pid, p in view.players.items()} == {pid: p.adp for pid, p in data.players.items()}
    assert _charts(view)[YOUNG].chart > _charts(data)[YOUNG].chart


def test_a_dynasty_list_moves_the_draft_board_but_the_live_value_stays_on_the_one_season_list(unanchored):
    listed = {YOUNG: 1.0, OLD: 2.0}
    data = replace(_aged(), dynasty_adp=MappingProxyType(listed))
    view = replay_dynasty.view(data)
    plain, dynasty = _charts(data), _charts(view)

    assert view.players[YOUNG].adp == 1.0 != data.players[YOUNG].adp              # the CPU draft follows the board
    expected = plain[OLD].healthy_chart * replay_dynasty_age.multiplier("WR", 32)     # below 1: a plain multiple
    assert dynasty[OLD].healthy_chart == pytest.approx(expected, abs=0.2)
    assert replay_dynasty.redraft(view.as_of(3)).players[YOUNG].adp == data.players[YOUNG].adp


def test_a_fresh_high_rookie_pick_is_worth_his_slot_and_it_fades_as_he_plays(unanchored):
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


def test_a_second_year_player_keeps_what_is_left_of_his_draft_capital_and_a_third_year_none(unanchored):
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


# ---------------- an injury in a dynasty league ----------------

HURT_FROM = 6


def _out_for_good(data, player_id: int = YOUNG):
    """`data` with `player_id` on IR from HURT_FROM to the end, never back (an ACL)."""
    tags = {(player_id, w): Injury("IR") for w in range(HURT_FROM, data.last_week + 1)}
    hurt = fakes.patched(fakes.tagged(data, tags), projected={(player_id, w): None for w in range(HURT_FROM, END + 1)},
                         actual={(player_id, w): None for w in range(HURT_FROM, END + 1)})
    return replace(hurt, returns=MappingProxyType({**hurt.returns, (player_id, HURT_FROM): 0}))


def test_a_season_ending_injury_costs_a_dynasty_player_only_this_seasons_share():
    data = _out_for_good(_aged())
    week = HURT_FROM + 3
    before = _charts(replay_dynasty.view(data), HURT_FROM - 1)[YOUNG]
    plain, dynasty = _charts(data, week)[YOUNG], _charts(replay_dynasty.view(data), week)[YOUNG]
    share = replay_dynasty_value.season_share(replay_dynasty.view(data), YOUNG, "WR", 1.0)

    assert plain.out and dynasty.out and plain.chart < 0.25 * plain.healthy_chart      # one season: nearly nothing
    assert dynasty.chart >= (1 - share) * before.healthy_chart * 0.9                   # a dynasty: every later season
    assert dynasty.chart < dynasty.healthy_chart <= before.healthy_chart * 1.04        # (x the bye bump at most)
    assert 0.10 < share < 0.30                                                          # a 22-year-old receiver (x2.1)


def test_the_season_share_shrinks_as_the_season_runs_out_and_is_larger_for_an_old_player():
    view = replay_dynasty.view(_aged())
    young, old = (replay_dynasty_value.season_share(view, pid, "WR", 1.0) for pid in (YOUNG, OLD))

    assert old > replay_dynasty_value.SEASON_SHARE > young
    assert replay_dynasty_value.season_share(view, OLD, "WR", 0.25) == pytest.approx(old / 4)
    assert replay_dynasty_value.injured(view, OLD, "WR", 500.0, 0.0, 0.0) == 500.0     # nothing this season left
    assert replay_dynasty_value.injured(view, OLD, "WR", 500.0, 500.0, 1.0) == 500.0   # healthy: unchanged
    assert replay_dynasty_value.injured(_aged(), OLD, "WR", 500.0, 40.0, 1.0) == 40.0  # not a dynasty season


@pytest.mark.parametrize("mode", ["redraft", "keeper"])
def test_an_injured_players_value_outside_a_dynasty_league_never_reads_the_dynasty_rule(mode, monkeypatch):
    data = replay_dynasty.for_league(_out_for_good(_aged()), fakes.fake_settings(mode=mode))
    plain = {pid: (v.chart, v.healthy_chart) for pid, v in _charts(data, HURT_FROM + 3).items()}

    def refused(*_args):
        raise AssertionError("a one-season league read the dynasty injury rule")

    monkeypatch.setattr(replay_dynasty_value, "injured", refused)
    from services import replay_values
    replay_values.clear_cache()
    assert {pid: (v.chart, v.healthy_chart) for pid, v in _charts(data, HURT_FROM + 3).items()} == plain


def test_a_player_with_no_team_late_in_the_season_risks_only_what_is_left_of_it():
    from services import replay_chart
    view = replay_dynasty.view(_aged())
    week = END - 2
    team = view.team_at(OLD, week)
    with_team = {"player_id": OLD, "position": "WR", "team": team,
                 "games_left": len(replay_chart._game_weeks(view, team, week, END))}
    free_agent = {**with_team, "team": None, "games_left": END - week + 1}     # replay_values._base: every week left

    hurt = replay_chart._dynasty(view, with_team, 500.0, 0.0, END)
    unattached = replay_chart._dynasty(view, free_agent, 500.0, 0.0, END)
    week_one = replay_dynasty_value.injured(view, OLD, "WR", 500.0, 0.0, 1.0)

    assert unattached == pytest.approx(hurt, rel=0.03)                          # about a sixth of the season's share
    assert 500.0 - unattached < 0.3 * (500.0 - week_one)


def test_a_superflex_leagues_rookie_qb_is_worth_at_least_the_pick_its_own_rookie_draft_spends_on_him():
    """FFC's rookie lists are 1-QB leagues': a league that starts two QBs drafts its rookie QBs earlier
    (replay_rookie_draft.superflex_places), and the floor reads that place there."""
    qb, wr1, wr2 = fakes.player_id("QB", 40), fakes.player_id("WR", 70), fakes.player_id("WR", 71)
    data = replace(BASE, experience=MappingProxyType({**BASE.experience, qb: 0, wr1: 0, wr2: 0}),
                   rookie_adp=MappingProxyType({wr1: 1.0, wr2: 2.0, qb: 3.0}),
                   rookie_stand_in=MappingProxyType({wr1: (1.0, 30), wr2: (2.0, 40), qb: (3.0, 1)}),
                   rookie_pick=MappingProxyType({qb: (3.0, 0), wr1: (1.0, 0)}))
    view = replay_dynasty.view(data)
    one, two = (replay_dynasty_value.floors(view, preseason=True, superflex=sf) for sf in (False, True))
    curve = replay_picks.curve()

    assert one[qb] == pytest.approx(replay_picks_fit.at(curve, 3.0))
    from services.replay_rookie_draft import superflex_places
    place = superflex_places(view)[qb]                                  # the place this league's rookie draft gives him
    assert place < 3.0 and two[qb] > one[qb] and two[qb] == pytest.approx(replay_picks_fit.at(curve, place))
    assert two[wr1] == one[wr1]                                                             # a receiver: unchanged


def _superflex_class(late: bool = False):
    """A rookie class of two receivers and a QB the NFL took first: 3rd on the 1-QB board, earlier in superflex.
    `late`: the second receiver has no ADP and no projection or game before week 4, so he joins the pool then."""
    qb, wr1, wr2 = fakes.player_id("QB", 40), fakes.player_id("WR", 70), fakes.player_id("WR", 71)
    data = replace(BASE, experience=MappingProxyType({**BASE.experience, qb: 0, wr1: 0, wr2: 0}),
                   rookie_adp=MappingProxyType({wr1: 1.0, wr2: 2.0, qb: 3.0}),
                   rookie_stand_in=MappingProxyType({wr1: (1.0, 30), wr2: (2.0, 40), qb: (3.0, 1)}),
                   rookie_pick=MappingProxyType({qb: (3.0, 0), wr1: (1.0, 0)}))
    if late:
        early = {key for key in (*data.projected, *data.actual) if key[0] == wr2 and key[1] < 4}
        data = replace(data, players=MappingProxyType({**data.players, wr2: replace(data.players[wr2], adp=None)}),
                       projected=MappingProxyType({k: v for k, v in data.projected.items() if k not in early}),
                       actual=MappingProxyType({k: v for k, v in data.actual.items() if k not in early}))
    return replay_dynasty.view(data), qb, wr2


def test_a_rookie_who_joins_the_pool_later_moves_no_superflex_floor():
    """The places are the draft-time class's (as_of(0)): a listed rookie with no ADP whose first projection comes in
    week 4 would otherwise push every QB after him down a place from that week on."""
    view, qb, late = _superflex_class(late=True)
    assert late not in view.as_of(0).players and late in view.as_of(5).players
    drafted, later = (replay_dynasty_value.floors(view.as_of(week), preseason=True, superflex=True)[qb] for week in (0, 5))
    assert later == drafted


def test_the_chart_reads_the_superflex_floor_only_in_a_league_that_starts_two_qbs():
    """replay_chart.base_charts passes `superflex` from the league's lineup: the same rookie QB opens at his superflex
    floor there and at his 1-QB floor in a 1-QB league."""
    from services import replay_slots
    view, qb, _ = _superflex_class()
    superflex = rv.league_settings(fakes.fake_settings(starters=replay_slots.PRESETS["superflex"]))
    one_floor, two_floor = (replay_dynasty_value.floors(view, preseason=True, superflex=sf)[qb] for sf in (False, True))
    one, two = (rv.knowledge(view, league, 1, END).by_id[qb].pre_chart for league in (LEAGUE, superflex))
    assert two_floor > one_floor + 1
    assert two >= two_floor - 0.1 and one < two_floor - 1
