"""Replay League rookie draft picks (services/replay_picks.py, replay_picks_fit.py): ids, ownership, the tradeable
window, labels, the rookie draft's owned slots and the value curve. Leagues are fakes.drafted_state() (12 teams, the
user is team 1, season fakes.SEASON)."""
import json
from dataclasses import replace

import pytest

from services import replay_picks as picks, replay_picks_fit as fit, replay_state as rs
from tests import replay_fakes as fakes

DYNASTY = fakes.fake_settings(mode="dynasty")
REDRAFT = fakes.fake_settings()
NEXT = DYNASTY.season + 1
USER, CPU = 1, 9


@pytest.fixture(scope="module")
def state() -> rs.State:
    return fakes.drafted_state(DYNASTY)


def played(state: rs.State, losers: list[int], weeks: int = 3) -> rs.State:
    """`weeks` regular-season results where every team in `losers` loses and everyone else wins or splits."""
    ids = [t.id for t in state.teams]
    results = []
    for week in range(1, weeks + 1):
        pairs = tuple(zip(ids[0::2], ids[1::2]))
        scores = {t: (60.0 if t in losers else 100.0 + t) for t in ids}
        results.append(rs.WeekResult(week, pairs, scores, {}, {}))
    return replace(state, results=tuple(results))


# ---------------- ids ----------------

@pytest.mark.parametrize("season, round_, team", [(2022, 1, 1), (2027, 5, 16), (2099, 3, 12)])
def test_a_pick_id_is_negative_and_reads_back(season, round_, team):
    pid = picks.pick_id(season, round_, team)

    assert pid < 0 and picks.parse(pid) == (season, round_, team)


@pytest.mark.parametrize("bad", [0, 7, 12_001, -5, -20_220_001])
def test_a_player_id_or_garbage_is_not_a_pick(bad):
    with pytest.raises(ValueError):
        picks.parse(bad)


def test_split_keeps_each_kind_in_the_order_given():
    first, second = picks.pick_id(NEXT, 1, 3), picks.pick_id(NEXT, 2, 3)

    assert picks.split((12, first, 7, second)) == ((12, 7), (first, second))
    assert picks.players((first, 5)) == (5,)


# ---------------- ownership and the window ----------------

def test_each_team_owns_its_picks_of_the_next_three_drafts_in_a_dynasty_league(state):
    owned = picks.owned(state, DYNASTY, USER)

    assert len(owned) == picks.TRADEABLE_YEARS * DYNASTY.rookie_rounds
    assert {picks.parse(p).season for p in owned} == {NEXT, NEXT + 1, NEXT + 2}
    assert all(picks.parse(p).team == USER and picks.owner(state, p) == USER for p in owned)


def test_a_redraft_or_keeper_league_has_no_picks(state):
    for settings in (REDRAFT, fakes.fake_settings(mode="keeper")):
        assert picks.owned(state, settings, USER) == [] and not picks.seasons(settings)
        with pytest.raises(ValueError, match="dynasty leagues only"):
            picks.check(state, settings, rs.team(state, USER), (picks.pick_id(NEXT, 1, USER),))


def test_a_transfer_moves_ownership_and_a_pick_sent_back_is_no_longer_stored(state):
    pick = picks.pick_id(NEXT, 2, CPU)

    moved = picks.transfer(state, pick, USER)
    back = picks.transfer(moved, pick, CPU)

    assert dict(moved.pick_owners) == {f"{NEXT}:2:{CPU}": USER} and picks.owner(moved, pick) == USER
    assert pick in picks.owned(moved, DYNASTY, USER) and pick not in picks.owned(moved, DYNASTY, CPU)
    assert dict(back.pick_owners) == {} and picks.owner(back, pick) == CPU


def test_labels_name_the_original_team_and_say_via_once_traded(state):
    pick = picks.pick_id(NEXT, 1, CPU)

    assert picks.label(state, pick) == f"{NEXT} round 1 (CPU 9)"
    assert picks.label(picks.transfer(state, pick, USER), pick) == f"{NEXT} round 1 (via CPU 9)"


@pytest.mark.parametrize("pick, message", [
    (picks.pick_id(NEXT + 3, 1, USER), "rookie drafts can be traded"),          # past the window
    (picks.pick_id(NEXT - 1, 1, USER), "rookie drafts can be traded"),          # this season's: drafted already
    (picks.pick_id(NEXT, 5, USER), "no such pick"),                              # a 4-round rookie draft
    (picks.pick_id(NEXT, 1, 13), "no such pick"),                                # a 12-team league
    (picks.pick_id(NEXT, 1, CPU), "doesn't own"),
])
def test_only_owned_picks_in_the_window_can_be_traded(state, pick, message):
    with pytest.raises(ValueError, match=message):
        picks.check(state, DYNASTY, rs.team(state, USER), (pick,))


def test_a_running_rookie_drafts_picks_are_made_by_their_owners_now(state):
    """slot_owner reads the draft running (the season after the last finished one); outside one, the slot's team."""
    slots = ((1, 12), (1, 3), (2, 12), (2, 3))
    history = (rs.SeasonSummary(DYNASTY.season, 1, ()),)
    drafting = replace(state, phase="draft", draft_kind="rookie", slots=slots, history=history)
    traded = picks.transfer(picks.transfer(drafting, picks.pick_id(NEXT, 1, 12), USER), picks.pick_id(NEXT, 2, 3), CPU)

    assert [picks.slot_owner(traded, *slot) for slot in slots] == [USER, 3, 12, CPU]
    assert [picks.slot_owner(drafting, *slot) for slot in slots] == [12, 3, 12, 3]
    assert [picks.slot_owner(replace(traded, phase="open"), *slot) for slot in slots] == [12, 3, 12, 3]


def test_a_state_with_traded_picks_round_trips_and_an_old_save_has_none(state):
    traded = picks.transfer(state, picks.pick_id(NEXT, 1, CPU), USER)

    assert rs.state_from_json(rs.to_json(traded)) == traded
    old = json.loads(rs.to_json(state))
    del old["pick_owners"]
    assert dict(rs.state_from_json(json.dumps(old)).pick_owners) == {}


# ---------------- value ----------------

def test_the_fitted_curve_never_rises_and_starts_high():
    curve = picks.curve()

    assert all(a >= b for a, b in zip(curve, curve[1:])) and curve[0] > 500 > curve[11]
    assert len(curve) >= 30


def test_isotonic_smoothing_pools_a_rise_and_weights_by_seasons():
    """Rank 2 (50, two seasons) and rank 3 (60, one season) pool to their weighted mean."""
    assert fit.curve([[100.0, 50.0, 60.0], [100.0, 50.0]]) == pytest.approx([100.0, 160 / 3, 160 / 3])
    assert fit.curve([[10.0, 20.0]]) == [15.0, 15.0]



def test_a_rookie_the_startup_list_leaves_out_is_no_observation_at_his_rank():
    """Rank 2 is priced by the one season that lists him there, not dragged down by the season that lacks him."""
    found = fit.curve([[100.0, None, 20.0], [100.0, 80.0, 20.0]])

    assert found == pytest.approx([100.0, 80.0, 20.0])
    assert fit.curve([[None, 50.0], [None, 30.0]]) == pytest.approx([40.0, 40.0])       # unpriced lead rank


def test_leave_one_out_scores_only_the_held_out_seasons_listed_rookies():
    errors = fit.leave_one_out({2019: [100.0, None], 2020: [100.0, 50.0]})

    assert errors == {2019: pytest.approx(0.0), 2020: pytest.approx(50.0 / 2 ** 0.5)}          # ranks 1 and 2 both read 100


def test_a_season_prices_each_rookie_at_his_startup_pick():
    rookies = [{"player_id": 7, "adp": 2.0}, {"player_id": 5, "adp": 1.0}, {"player_id": 9, "adp": 3.0}]
    startup = [{"player_id": 5, "adp": 1.0}, {"player_id": 7, "adp": 41.0}]

    found = fit.season_values(rookies, startup)

    assert found[:2] == pytest.approx([1000.0, 1000.0 / 2.718281828])      # pick_value: exp(-(pick - 1) / 40)
    assert found[2] is None                                                  # off the startup list: no observation


def test_leave_one_out_scores_each_season_on_a_curve_fitted_without_it():
    errors = fit.leave_one_out({2019: [100.0, 50.0], 2020: [100.0, 50.0], 2021: [130.0, 50.0]})

    assert errors[2019] == pytest.approx(errors[2020]) and errors[2021] > errors[2019] > 0


def test_before_any_game_every_next_draft_pick_is_worth_the_rounds_average(state):
    """12 teams: any slot of round 1 alike, so the price is the curve's mean over picks 1-12, the same for every team
    (above the price of the middle slot: the curve is convex)."""
    curve = picks.curve()

    found = {picks.value(state, DYNASTY, None, picks.pick_id(NEXT, 1, team.id)) for team in state.teams}

    assert found == {round(sum(curve[:12]) / 12, 1)}
    assert found.pop() > fit.at(curve, (DYNASTY.teams + 1) / 2)
    assert picks.slots(state, DYNASTY)[CPU] == pytest.approx(6.5)


def test_early_in_the_season_the_standings_only_lean_the_price(state):
    """Three weeks in, the winless team's first is worth the most and the best team's the least, but both stay far
    from the first and last picks' prices: most of the season is still to play."""
    season = played(state, [CPU])
    best = rs.standings(season)[0]["team_id"]
    worst_pick = picks.value(season, DYNASTY, None, picks.pick_id(NEXT, 1, CPU))
    best_pick = picks.value(season, DYNASTY, None, picks.pick_id(NEXT, 1, best))

    assert picks.curve()[11] < best_pick < picks.value(state, DYNASTY, None, picks.pick_id(NEXT, 1, best))
    assert picks.value(state, DYNASTY, None, picks.pick_id(NEXT, 1, CPU)) < worst_pick < picks.curve()[0]
    assert 1.0 < picks.slots(season, DYNASTY)[CPU] < 4.0
    # a later draft's pick stays any slot alike whatever the standings
    later = picks.pick_id(NEXT + 1, 1, CPU)
    assert picks.value(season, DYNASTY, None, later) == picks.value(state, DYNASTY, None, later)


def test_after_the_regular_season_a_non_playoff_pick_is_its_place(state):
    """CPU 9 lost every game: its pick is the first of the round."""
    season = played(state, [CPU], weeks=DYNASTY.regular_season_weeks)

    assert picks.value(season, DYNASTY, None, picks.pick_id(NEXT, 1, CPU)) == round(picks.curve()[0], 1)
    assert picks.slots(season, DYNASTY)[CPU] == 1.0


def test_a_later_drafts_pick_loses_the_yearly_discount_per_year(state):
    now, one, two = (picks.value(state, DYNASTY, None, picks.pick_id(NEXT + n, 1, USER)) for n in range(3))

    assert one == pytest.approx(now * picks.YEAR_DISCOUNT, abs=0.1)
    assert two == pytest.approx(now * picks.YEAR_DISCOUNT ** 2, abs=0.1)


def test_a_smaller_league_reads_the_curve_at_its_own_overall_pick():
    """A 6-team league's 2.01 is the 7th rookie taken (a 12-team 1.07)."""
    six = fakes.fake_settings(mode="dynasty", teams=6, playoff_teams=4)
    small = fakes.drafted_state(six)
    season = played(small, [3], weeks=six.regular_season_weeks)        # team 3 worst: slot 1

    assert picks.value(season, six, None, picks.pick_id(NEXT, 2, 3)) == round(picks.curve()[6], 1)


def test_the_value_reads_only_the_results_so_far(state):
    """Results not yet played are not in the state: adding a week changes a pick only through the standings."""
    before, after = played(state, [CPU], weeks=2), played(state, [CPU, 5], weeks=3)
    pick = picks.pick_id(NEXT, 1, 5)

    assert picks.value(before, DYNASTY, None, pick) != picks.value(after, DYNASTY, None, pick)
    assert picks.value(before, DYNASTY, None, pick) == picks.value(played(state, [CPU], weeks=2), DYNASTY, None, pick)
