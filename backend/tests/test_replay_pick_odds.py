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
        assert all(sum(row[j] for row in found.values()) == pytest.approx(1.0, abs=1e-4) for j in range(10))  # Sinkhorn
        # settles slowly on a nearly decided table (3.9e-5 after BALANCE_STEPS on one season path, 1.6e-5 after 3000)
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


# ---------------- this week's trades are undone before the strength is read ----------------

def _traded(week_offset: int) -> tuple[rs.State, rs.State, int, int, rs.Settings]:
    """(before, after): team 2's best skill player traded to team 3 for team 3's worst, the accepted Offer dated
    `week_offset` weeks before the state's week; the Offer also carries a pick id."""
    settings = fakes.fake_settings(mode="dynasty")
    before = fakes.drafted_state(settings)
    know = fakes.fake_knowledge(1, settings)
    two, three = rs.team(before, 2), rs.team(before, 3)
    star = max((p for p in two.roster if know.by_id[p].position in ("RB", "WR")), key=lambda p: know.by_id[p].chart)
    scrub = min((p for p in three.roster if know.by_id[p].position in ("RB", "WR")), key=lambda p: know.by_id[p].chart)
    moved = rs.with_team(rs.with_team(before, replace(two, roster=tuple(p if p != star else scrub for p in two.roster))),
                         replace(three, roster=tuple(p if p != scrub else star for p in three.roster)))
    deal = rs.Offer(1, before.week - week_offset, 2, 3, (star, picks.pick_id(settings.season + 1, 2, 2)), (scrub,),
                    "accepted")
    return before, replace(moved, offers=(deal,)), star, scrub, settings


def _firsts(state: rs.State, settings: rs.Settings) -> list[float]:
    know = fakes.fake_knowledge(1, settings)
    return [picks.value(state, settings, know, picks.pick_id(settings.season + 1, 1, team)) for team in (2, 3)]


def test_a_star_traded_this_week_moves_no_pick_until_a_game_is_played_with_it():
    """The dump-your-starters exploit: team 2 sends its best player away; its first and team 3's keep their price
    this week, and move once the trade is from an earlier week."""
    before, now, _, _, settings = _traded(0)
    _, earlier, _, _, _ = _traded(1)

    assert _firsts(now, settings) == _firsts(before, settings)
    weaker, stronger = _firsts(earlier, settings)
    assert weaker > _firsts(before, settings)[0] and stronger < _firsts(before, settings)[1]


def test_undoing_a_trade_puts_the_players_back_and_never_a_pick():
    before, now, star, scrub, _ = _traded(0)

    rosters = odds._rosters(now)

    assert star in rosters[2] and scrub not in rosters[2] and star not in rosters[3] and scrub in rosters[3]
    assert all(pid >= 0 for held in rosters.values() for pid in held)
    assert rosters == {team.id: tuple(sorted(rs.counted(team))) for team in before.teams}


# ---------------- the race, worked out by hand ----------------

def test_one_game_left_gives_the_rank_odds_worked_out_by_hand():
    """Four teams, one coin-flip game each left (A v D, B v C), the points deciding a tie on wins (spread 0):
    A 2-0 (300 points), B 1-0-1 (250: 1.5 wins), C 1-1 (200), D 0-1-1 (100: 0.5 wins). Taken one team at a time,
    the others independent:
    A ends 2 or 3; only B's 2.5 over A's 2 passes it (1/4): A first 3/4, second 1/4.
    B at 1.5 (1/2): A above, C above at 2 (1/2), D at 1.5 ties but has fewer points: 2nd or 3rd alike;
      B at 2.5 (1/2): only A at 3 above (1/2): 1st or 2nd alike. So B: 1/4, 1/2, 1/4.
    C at 1 (1/2): A and B above, D above at 1.5 (1/2): 3rd or 4th; C at 2: A above (a tie at 2 has fewer points),
      B above at 2.5 (1/2): 2nd or 3rd. So C: 0, 1/4, 1/2, 1/4.
    D at 0.5: last; at 1.5 (1/2): A and B above (B's tie has more points), C above at 2 (1/2). So D: 0, 0, 1/4, 3/4.
    Every rank's column already sums to 1, so the balancing leaves the table as it is."""
    rows = [{"team_id": team, "wins": wins, "ties": ties, "points_for": points}
            for team, wins, ties, points in ((1, 2, 0, 300.0), (2, 1, 1, 250.0), (3, 1, 0, 200.0), (4, 0, 1, 100.0))]

    ranks = odds._rank_odds(*odds._race(rows, (((1, 4), (2, 3)),), None, []))

    expected = {1: [0.75, 0.25, 0, 0], 2: [0.25, 0.5, 0.25, 0], 3: [0, 0.25, 0.5, 0.25], 4: [0, 0, 0.25, 0.75]}
    assert {team: pytest.approx(row, abs=1e-9) for team, row in expected.items()} == ranks


def test_two_teams_level_on_wins_rank_by_points():
    """No game left: the one with more points is above. One game left: a 30-point lead holds more often than not."""
    rows = ((1, 5.0, 900.0), (2, 5.0, 870.0))

    done = odds._rank_odds(rows, ((1.0,), (1.0,)), (0.0, 0.0), 0.0)
    level = odds._rank_odds(rows, ((0.5, 0.5), (0.5, 0.5)), (0.0, 0.0), 60.0)

    assert done == {1: [1.0, 0.0], 2: [0.0, 1.0]}
    assert 0.5 < level[1][0] < 1.0 and level[1][0] == pytest.approx(level[2][1])


# ---------------- three-round brackets ----------------

def _sums(found, teams: int) -> None:
    assert all(sum(row) == pytest.approx(1.0) for row in found.values())
    assert all(sum(row[s] for row in found.values()) == pytest.approx(1.0) for s in range(teams))


@pytest.mark.parametrize("spots", [6, 8])
def test_a_three_round_bracket_settles_round_by_round(spots):
    """12 teams, 6 or 8 in the bracket (slot 12 = champion, 9-12 the semi-finalists' places, 13 - P to 8 the
    first-round losers'). Before it: a bye seed (6 teams: seeds 1-2) ends 1-4 alike, every other seed 1-4 or the
    losers' places half and half. After round one: the losers split their places, the semi-finalists 1-4. In the
    final week: the final's two split slots 11-12, the third-place game's 9-10. After the final: exact."""
    settings = small(teams=12, playoff_teams=spots, regular_season_weeks=3, trade_deadline_week=2)
    done = complete(settings)
    weeks = settings.regular_season_weeks
    seeds = [row["team_id"] for row in rs.standings(done)][:spots]
    byes = 8 - spots
    losers = range(12 - spots, 8)                              # slots of places 5..P (0-based: places P..5)

    before = odds.slot_odds(_upto(done, weeks), settings)
    _sums(before, 12)
    for seed, team in enumerate(seeds, start=1):
        top = 0.25 if seed <= byes else 0.125
        assert before[team][8:] == pytest.approx((top,) * 4)
        assert [before[team][s] for s in losers] == pytest.approx([0.0 if seed <= byes else 0.5 / (spots - 4)] * (spots - 4))

    after_one = odds.slot_odds(_upto(done, weeks + 1), settings)
    _sums(after_one, 12)
    semis = {team for game in done.results[weeks + 1].matchups[:2] for team in game}
    for team in seeds:
        if team in semis:
            assert after_one[team][8:] == pytest.approx((0.25,) * 4)
        else:
            assert [after_one[team][s] for s in losers] == pytest.approx([1 / (spots - 4)] * (spots - 4))

    final_week = odds.slot_odds(_upto(done, weeks + 2), settings)
    _sums(final_week, 12)
    final, third = done.results[weeks + 2].matchups[:2]
    assert all(final_week[team][10:] == pytest.approx((0.5, 0.5)) for team in final)
    assert all(final_week[team][8:10] == pytest.approx((0.5, 0.5)) for team in third)

    settled = odds.slot_odds(done, settings)
    _sums(settled, 12)
    assert all(max(row) == 1.0 for row in settled.values())
    assert {team: row.index(1.0) + 1 for team, row in settled.items()} == _picked_slots(done, settings)
