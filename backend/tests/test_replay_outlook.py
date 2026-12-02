"""Replay League: does a dynasty CPU rebuild, contend or hold? (services/replay_outlook.py, read through replay_styles.)

Leagues are test_replay_trades' (fakes.drafted_state() on its plain chart: 12 teams, 4 playoff spots, a 14-week regular
season; the user is team 1) in dynasty mode. `results` (test_replay_styles) gives the team one game a week against the
first other team and every other game a tie, so the playoff line sits at half the weeks played.
"""
import math
from dataclasses import replace

import pytest

from services import replay_dynasty_age, replay_outlook as ro, replay_state as rs, replay_styles as st
from tests import replay_fakes as fakes
from tests.test_replay_offseason import with_places
from tests.test_replay_styles import results
from tests.test_replay_trades import NEEDS_RB, SETTINGS, league

DYNASTY = replace(SETTINGS, mode="dynasty")
CPU = NEEDS_RB
OLD, YOUNG = 33, 21


@pytest.fixture
def ages(monkeypatch):
    """The dynasty market's age multiple: 0.6 at 30 or older, 1.3 at 22 or younger, 1 between."""
    monkeypatch.setattr(replay_dynasty_age, "multiplier",
                        lambda position, age: 1.0 if age is None else 0.6 if age >= 30 else 1.3 if age <= 22 else 1.0)


def dynasty(week: int = 1):
    """The league with no ages on record (the record alone decides); `aged` gives a test the ages it is about."""
    state, know = league(week, DYNASTY)
    return state, replace(know, age={})


def aged(state, know, team_id: int, age: int):
    """Every player 26 (no lean), the team's at `age`."""
    held = set(rs.held(rs.team(state, team_id)))
    return replace(know, age={pid: age if pid in held else 26 for pid in know.by_id})


def look(state, know=None, team_id: int = CPU, settings=DYNASTY) -> str:
    return st.outlook(state, settings, know, team_id)


# ---------------- the race ----------------

def test_nobody_rebuilds_or_contends_before_the_race_forms():
    state, know = dynasty()
    early = results(state, CPU, [False, False])

    assert set(ro.outlooks(early, DYNASTY, know).values()) == {ro.HOLD}


def test_one_game_out_in_week_five_holds_and_three_out_in_week_ten_rebuilds():
    state, know = dynasty()
    one_out = results(state, CPU, [True, False, False, False])                  # 1-3, the line at 2
    three_out = results(state, CPU, [True] + [False] * 8)                       # 1-8, the line at 4.5

    assert look(one_out, know) == ro.HOLD
    assert look(three_out, know) == ro.REBUILD
    assert st.rebuilding(three_out, DYNASTY, CPU, know) and not st.in_spot(three_out, DYNASTY, CPU, know)


def test_a_team_in_a_playoff_spot_contends():
    state, know = dynasty()
    winning = results(state, CPU, [True, True, True])

    assert look(winning, know) == ro.CONTEND
    assert st.contending(winning, DYNASTY, CPU, know) and st.in_spot(winning, DYNASTY, CPU, know)


def test_the_odds_are_a_coin_flip_race_over_the_weeks_left():
    wins = {1: 3.0, 2: 2.0, 3: 1.0}
    points = {1: 300.0, 2: 200.0, 3: 100.0}

    odds = ro._odds(wins, points, spots=1, left=2)                             # two coin-flip weeks: spread 1
    assert odds[1] == pytest.approx(0.933, abs=0.001)                          # +1.5 games over the first out
    assert odds[2] == pytest.approx(0.067, abs=0.001) and odds[3] < 0.01
    assert ro._odds(wins, points, spots=1, left=0) == {1: 1.0, 2: 0.0, 3: 0.0}
    assert set(ro._odds(wins, points, spots=3, left=4).values()) == {1.0}     # everyone is in


# ---------------- the roster ----------------

def test_an_old_roster_gives_up_sooner_and_a_young_one_never_rebuilds(ages):
    state, know = dynasty()
    behind = results(state, CPU, [True, False, False, False, False])           # 1-4, the line at 2.5: about 17%

    assert look(behind, aged(state, know, CPU, 26)) == ro.HOLD
    assert look(behind, aged(state, know, CPU, OLD)) == ro.REBUILD
    hopeless = results(state, CPU, [False] * 9)
    assert look(hopeless, aged(state, know, CPU, YOUNG)) == ro.HOLD
    assert look(hopeless, aged(state, know, CPU, 26)) == ro.REBUILD


def test_with_no_ages_on_record_the_record_alone_decides(ages):
    state, know = dynasty()
    hopeless = results(state, CPU, [False] * 9)

    assert ro._groups(state, replace(know, age={})) == (frozenset(), frozenset())
    assert look(hopeless, replace(know, age={})) == look(hopeless, None) == ro.REBUILD


def test_the_age_lean_is_chart_weighted_and_ignores_unknown_ages(ages):
    state, know = dynasty()
    roster = rs.team(state, CPU).roster
    best = max(roster, key=lambda p: know.by_id[p].chart)
    rest = [p for p in roster if p != best]

    assert ro.age_lean(replace(know, age={best: OLD}), roster) == pytest.approx(math.log(0.6))
    assert ro.age_lean(replace(know, age={}), roster) == 0.0
    mixed = ro.age_lean(replace(know, age={best: OLD, **{p: YOUNG for p in rest}}), roster)
    assert math.log(0.6) < mixed < math.log(1.3)


# ---------------- stability ----------------

def test_one_result_never_flips_a_team_back_and_forth(monkeypatch):
    """Scripted odds by week: 10%, 20%, 10%, 20%, 31%. Without the bands the read would flip four times."""
    state, know = dynasty()
    by_left = {14 - week: odds for week, odds in zip(range(3, 8), (0.10, 0.20, 0.10, 0.20, 0.31))}
    monkeypatch.setattr(ro, "_odds", lambda wins, points, spots, left: dict.fromkeys(wins, by_left[left]))
    reads = [look(results(state, CPU, [False] * weeks), know) for weeks in range(3, 8)]

    assert reads == [ro.REBUILD, ro.REBUILD, ro.REBUILD, ro.REBUILD, ro.HOLD]
    assert [ro._step(ro.CONTEND, odds, False, False) for odds in (0.4, 0.3)] == [ro.CONTEND, ro.HOLD]
    assert ro._step(ro.HOLD, 0.4, False, False) == ro.HOLD


def test_turned_names_the_teams_whose_outlook_the_last_result_changed():
    state, know = dynasty()
    before = results(state, CPU, [True] + [False] * 4)                         # 1-4: about 17%
    after = results(state, CPU, [True] + [False] * 5)                          # 1-5: about 11%

    changed = ro.turned(after, DYNASTY, know)
    assert look(before, know) != look(after, know) == ro.REBUILD and changed[CPU] == ro.REBUILD
    assert ro.turned(after, SETTINGS, know) == {} and ro.turned(state, DYNASTY, know) == {}


# ---------------- last season ----------------

def test_the_rookie_draft_reads_last_seasons_finish_and_it_carries_into_the_new_season(ages):
    state, know = dynasty()
    places = {team.id: place for place, team in enumerate(state.teams, start=1)}
    drafting = replace(with_places(state, places), phase="draft", draft_kind="rookie", results=())
    last, middle, top = state.teams[-1].id, state.teams[5].id, state.teams[0].id     # 12th, 6th, 1st of 12

    reads = ro.outlooks(drafting, DYNASTY, know)
    assert (reads[top], reads[middle], reads[last]) == (ro.CONTEND, ro.HOLD, ro.REBUILD)
    assert look(drafting, aged(state, know, last, YOUNG), last) == ro.HOLD
    assert look(drafting, aged(state, know, middle, OLD), middle) == ro.REBUILD
    started = replace(drafting, phase="open", draft_kind="startup", week=1)
    assert ro.outlooks(started, DYNASTY, know) == reads                       # until this season's race forms


# ---------------- other leagues ----------------

@pytest.mark.parametrize("mode", ["redraft", "keeper"])
def test_other_leagues_keep_the_plain_in_or_out_of_a_spot_read(mode, ages):
    settings = replace(SETTINGS, mode=mode)
    state, know = league(settings=settings)
    losing, winning = results(state, CPU, [False] * 3), results(state, CPU, [True] * 3)

    assert look(losing, aged(state, know, CPU, YOUNG), settings=settings) == ro.REBUILD     # ages play no part
    assert look(winning, know, settings=settings) == ro.CONTEND
    assert look(results(state, CPU, [False] * 2), know, settings=settings) == ro.HOLD
    assert st.mind_for(losing, settings, aged(state, know, CPU, OLD), rs.team(losing, CPU)).outlook == ro.HOLD


# ---------------- no hindsight ----------------

@pytest.mark.parametrize("week", [4, 9])
def test_the_outlook_never_sees_the_future(week, ages):
    state = results(replace(fakes.drafted_state(DYNASTY), week=week), CPU, [False] * (week - 1))
    data = fakes.fake_season()
    data = replace(data, age={pid: OLD if pid % 3 == 0 else YOUNG if pid % 3 == 1 else 26 for pid in data.players})
    known = fakes.fake_knowledge(week, DYNASTY, data)
    changed = fakes.fake_knowledge(week, DYNASTY, fakes.future_changed(data, after_week=week - 1))

    assert dict(ro.outlooks(state, DYNASTY, known)) == dict(ro.outlooks(state, DYNASTY, changed))
    assert ro.turned(state, DYNASTY, known) == ro.turned(state, DYNASTY, changed)
