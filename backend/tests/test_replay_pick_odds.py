"""Where a team's rookie pick will fall (services/replay_pick_odds.py) and what replay_picks prices it at: the odds sum
to one both ways, settle as the season is played, and at its end equal the draft order replay_offseason makes."""
from dataclasses import replace

import pytest

from services import replay_offseason as off, replay_pick_odds as odds, replay_picks as picks, replay_state as rs
from tests import replay_fakes as fakes
from tests.test_replay_offseason import SEED, complete, small

TEAMS = 6


def _picked_slots(state: rs.State, settings: rs.Settings) -> dict[int, int]:
    """{team: its round-1 slot} in the rookie draft replay_offseason would make from this finished season."""
    order = [team for round_, team in off.rookie_slots(state, settings, SEED) if round_ == 1]
    return {team: slot for slot, team in enumerate(order, start=1)}


def _upto(state: rs.State, weeks: int) -> rs.State:
    return replace(state, results=state.results[:weeks])


def test_at_the_end_every_pick_is_priced_at_its_place_in_the_rookie_draft():
    settings = small()
    done = complete(settings)

    expected = _picked_slots(done, settings)

    assert picks.slots(done, settings) == {team: float(slot) for team, slot in expected.items()}
    for team, slot in expected.items():
        assert picks.value(done, settings, None, picks.pick_id(settings.season + 1, 1, team)) == round(
            picks.curve()[slot - 1], 1)


def test_once_the_regular_season_is_over_the_non_playoff_picks_are_known():
    settings = small()
    done = complete(settings)
    regular = _upto(done, settings.regular_season_weeks)
    expected = _picked_slots(done, settings)

    found = odds.slot_odds(regular, settings)

    for team, slot in expected.items():
        if slot <= TEAMS - settings.playoff_teams:
            assert found[team][slot - 1] == 1.0
        else:                            # a playoff team: one of the last four slots, each alike before the bracket
            assert found[team][:TEAMS - settings.playoff_teams] == (0.0,) * (TEAMS - settings.playoff_teams)
            assert found[team][TEAMS - settings.playoff_teams:] == pytest.approx((0.25,) * 4)


def test_the_bracket_settles_the_playoff_picks_round_by_round():
    settings = small()
    done = complete(settings)
    semis = odds.slot_odds(_upto(done, settings.regular_season_weeks + 1), settings)
    final = done.results[-1]
    winner = max(final.matchups[0], key=final.scores.__getitem__)

    assert semis[winner][-2:] == pytest.approx((0.5, 0.5))       # in the final: the last or next-to-last slot
    assert odds.slot_odds(done, settings)[winner][-1] == 1.0        # the champion picks last


def test_with_a_lottery_the_non_playoff_picks_carry_the_lotterys_odds():
    settings = small(teams=10, rookie_order="lottery")
    done = complete(settings)
    standing = rs.standings(done)
    worst, last_out = standing[-1]["team_id"], standing[settings.playoff_teams]["team_id"]

    found = odds.slot_odds(done, settings)

    assert found[worst][0] == pytest.approx(6 / 21)                 # weights 6..1 for the six teams outside
    assert found[last_out][0] == pytest.approx(1 / 21)
    assert sum(found[worst][:6]) == pytest.approx(1.0) and found[worst][6:] == (0.0,) * 4
    priced = [picks.value(done, settings, None, picks.pick_id(settings.season + 1, 1, row["team_id"]))
              for row in reversed(standing[settings.playoff_teams:])]
    assert priced == sorted(priced, reverse=True)                   # the worse the record, the dearer the pick
    assert priced[0] < picks.curve()[0]


def test_the_lottery_odds_sum_to_one_for_every_team_and_every_slot():
    table = odds._lottery_odds(6)

    assert all(sum(row) == pytest.approx(1.0) for row in table)
    assert all(sum(row[j] for row in table) == pytest.approx(1.0) for j in range(6))


def test_mid_season_every_team_and_every_slot_sum_to_one_and_the_league_keeps_its_worth():
    settings = small(teams=10, regular_season_weeks=9, trade_deadline_week=6)
    done = complete(settings)
    nxt = settings.season + 1
    every = [picks.pick_id(nxt, 1, team.id) for team in done.teams]
    before = sum(picks.values(_upto(done, 0), settings, every).values())

    for weeks in (1, 4, 8, settings.regular_season_weeks):
        found = odds.slot_odds(_upto(done, weeks), settings)
        assert all(sum(row) == pytest.approx(1.0) for row in found.values())
        assert all(sum(row[j] for row in found.values()) == pytest.approx(1.0, abs=1e-5) for j in range(10))
        assert sum(picks.values(_upto(done, weeks), settings, every).values()) == pytest.approx(before, abs=1.0)


def test_one_week_in_the_prices_have_barely_moved():
    """The testers' case: after one game a 0-1 team's first was 708 and a 1-0 team's 56. Now both sit near the
    round's average."""
    settings = small(teams=10, regular_season_weeks=13, trade_deadline_week=10)
    done = complete(settings)
    nxt = settings.season + 1
    average = sum(picks.curve()[:10]) / 10
    one = {team.id: picks.value(_upto(done, 1), settings, None, picks.pick_id(nxt, 1, team.id)) for team in done.teams}

    assert max(one.values()) < 1.35 * average and min(one.values()) > 0.7 * average


# ---------------- projected strength (the user's ruling: not the middle of the round in August) ----------------

def _stacked(settings: rs.Settings) -> tuple[rs.State, int, int]:
    """A drafted league where team 2 holds the best half of team 3's roster and team 3 the worst of team 2's:
    (state, strongest, weakest)."""
    state = fakes.drafted_state(settings)
    know = fakes.fake_knowledge(1, settings)
    two, three = rs.team(state, 2), rs.team(state, 3)
    by_chart = sorted((*two.roster, *three.roster), key=lambda pid: -know.by_id[pid].chart)
    strong, weak = [], []
    for pid in by_chart:                    # the better of each pair to team 2, at the same position
        position = know.by_id[pid].position
        mine = sum(know.by_id[p].position == position for p in strong)
        theirs = sum(know.by_id[p].position == position for p in weak)
        (strong if mine <= theirs and len(strong) < len(two.roster) else weak).append(pid)
    state = rs.with_team(rs.with_team(state, replace(two, roster=tuple(strong))), replace(three, roster=tuple(weak)))
    return state, 2, 3


def test_before_week_one_a_stacked_teams_first_is_cheap_and_a_weak_teams_dear():
    settings = fakes.fake_settings(mode="dynasty")
    state, strong, weak = _stacked(settings)
    know = fakes.fake_knowledge(1, settings)
    nxt = settings.season + 1
    every = {team.id: picks.pick_id(nxt, 1, team.id) for team in state.teams}

    priced = picks.values(state, settings, list(every.values()), know)

    average = sum(picks.curve()[:12]) / 12
    assert priced[every[strong]] < 0.8 * average < 1.25 * average < priced[every[weak]]
    assert sum(priced.values()) == pytest.approx(12 * average, abs=2.0)          # the league keeps its worth
    assert picks.values(state, settings, list(every.values())) == {pid: round(average, 1) for pid in every.values()}


def test_the_strength_reads_only_what_is_known_before_the_week():
    settings = fakes.fake_settings(mode="dynasty")
    state, strong, weak = _stacked(settings)
    data = fakes.fake_season()
    changed = fakes.future_changed(data, after_week=4)     # week 4 projections are known in week 4
    week = replace(state, week=4)
    ids = [picks.pick_id(settings.season + 1, 1, team.id) for team in state.teams]

    real = picks.values(week, settings, ids, fakes.fake_knowledge(4, settings, data))

    assert picks.values(week, settings, ids, fakes.fake_knowledge(4, settings, changed)) == real
