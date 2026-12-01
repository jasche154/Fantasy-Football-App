"""A keeper league between seasons (services/replay_keepers.py): costs under both rules, the same-round clash, the
yearly step, the CPUs' choice, the release and the keeper snake."""
from collections import Counter
from dataclasses import replace

import pytest

import tests.replay_fakes as fakes
from services import replay_game as rg, replay_keepers as keepers, replay_offseason as off, replay_state as rs
from tests.test_replay_offseason import FIRST, SECOND, SEED, complete, play_season, rolled, small

ROUND = small(mode="keeper", keeper_cost="round", keepers=3)
FREE = small(mode="keeper", keeper_cost="free", keepers=2)


def _know(state, settings, data=SECOND):
    return rg.knowledge(state, settings, data, seed=rs.season_seed(SEED, settings, state))


def _in_keepers(settings):
    new, state = rolled(settings)
    assert state.phase == "keepers" and state.draft_kind == "keeper"
    return new, state


def test_a_keeper_costs_his_draft_round_and_a_pickup_the_last_round():
    new, state = _in_keepers(ROUND)
    done = complete(ROUND)
    drafted = {pick.player_id: pick.round for pick in done.picks}
    user = rs.user_team(state)

    costs = dict(off.keeper_options(state, new, _know(state, new))[user.id])

    for pid in user.roster:
        assert costs[pid] == drafted.get(pid, new.rounds), pid
    assert set(costs) == set(rs.held(user))


def test_free_keepers_have_no_cost_round():
    new, state = _in_keepers(FREE)
    assert {cost for options in off.keeper_options(state, new, _know(state, new)).values() for _, cost in options} == {None}


def test_two_keepers_at_one_round_the_second_costs_the_round_before():
    new, state = _in_keepers(ROUND)
    a, b, c = rs.user_team(state).roster[:3]
    state = replace(state, draft_round={a: 5, b: 5, c: 1}, kept=())

    assert keepers._rounds(state, new, [a, b, c]) == {c: 1, a: 5, b: 4}
    assert keepers._rounds(state, new, [b, a]) == {b: 5, a: 4}
    state = replace(state, draft_round={a: 1, b: 1})
    assert keepers._rounds(state, new, [a, b]) == {a: 1, b: 2}            # nothing before round 1: the next free


def test_free_keepers_take_the_first_rounds_in_the_order_chosen():
    new, state = _in_keepers(FREE)
    a, b = rs.user_team(state).roster[:2]
    assert keepers._rounds(state, new, [b, a]) == {b: 1, a: 2}


def test_choosing_keepers_releases_the_rest_and_opens_the_keeper_snake():
    new, state = _in_keepers(ROUND)
    know = _know(state, new)
    user = rs.user_team(state)
    mine = list(user.roster[:2])

    chosen = keepers.choose_keepers(state, new, know, mine, SEED)

    assert chosen.phase == "draft" and chosen.draft_kind == "keeper" and chosen.picks == ()
    assert rs.user_team(chosen).roster == tuple(mine)
    assert all(len(t.roster) <= new.keepers for t in chosen.teams)
    assert set(chosen.kept) == {pid for t in chosen.teams for pid in t.roster}
    rounds = {pid: chosen.draft_round[pid] for pid in mine}
    picks = Counter(team for _, team in chosen.slots)
    assert all(picks[t.id] == new.rounds - len(t.roster) for t in chosen.teams)
    assert all((rounds[pid], user.id) not in chosen.slots for pid in mine)
    order = [team for round_, team in chosen.slots if round_ == 1 and team in chosen.draft_order]
    assert chosen.draft_order[0] == chosen.history[-1].standings[-1].team_id and order
    assert not chosen.locked and "kept" in chosen.events[-1].text


def test_cpus_keep_players_worth_more_than_their_round_buys():
    new, state = _in_keepers(ROUND)
    know = _know(state, new)
    buys = keepers._buys(know, new)

    chosen = keepers.choose_keepers(state, new, know, [], SEED)

    for team in chosen.teams:
        if team.is_user:
            continue
        assert len(team.roster) <= new.keepers
        for pid in team.roster:
            assert know.by_id[pid].chart > keepers._round_value(buys, new, keepers._base_cost(state, new, pid))
    assert sum(len(t.roster) for t in chosen.teams if not t.is_user) > 0


@pytest.mark.parametrize("ids, message", [
    ("too many", "at most 3"), ("twice", "listed twice"), ("stranger", "on your roster")])
def test_the_users_keepers_are_checked(ids, message):
    new, state = _in_keepers(ROUND)
    user, other = rs.user_team(state), next(t for t in state.teams if not t.is_user)
    chosen = {"too many": user.roster[:4], "twice": (user.roster[0],) * 2, "stranger": other.roster[:1]}[ids]
    with pytest.raises(ValueError, match=message):
        keepers.choose_keepers(state, new, _know(state, new), chosen, SEED)


def test_keepers_that_leave_too_few_picks_for_a_lineup_are_refused():
    settings = small(mode="keeper", keepers=6, bench=1)
    new, state = _in_keepers(settings)
    user = rs.user_team(state)
    same = [pid for pid in user.roster if SECOND.players[pid].position == "RB"]
    state = rs.with_team(state, replace(user, roster=(*user.roster, *[fakes.player_id("RB", 80 + n) for n in range(6)])))
    six = [*same, *[fakes.player_id("RB", 80 + n) for n in range(6)]][:6]
    with pytest.raises(ValueError, match="too few picks"):
        keepers.choose_keepers(state, new, _know(state, new), six, SEED)


def test_a_keeper_league_plays_through_a_rollover_and_the_cost_steps_up_a_round_a_year():
    new, state = _in_keepers(ROUND)
    seed = rs.season_seed(SEED, new, state)
    user = rs.user_team(state)
    star = max(user.roster, key=lambda pid: _know(state, new).by_id[pid].chart)
    first_cost = dict(off.keeper_options(state, new, _know(state, new))[user.id])[star]

    drafted = rg.choose_keepers(state, new, SECOND, [star], seed=seed)
    assert drafted.phase == "draft" and rg.replay_draft.on_the_clock(drafted, new) == user.id
    second = play_season(drafted, new, SECOND, seed)
    assert all(len(t.roster) + len(t.ir) <= new.roster_size for t in second.teams)
    assert second.history[-1].season == SECOND.season and second.draft_round[star] == first_cost

    third = fakes.next_season(SECOND)
    later = off.next_settings(new, third.season, None)
    rolled_again = rg.next_season(second, later, third, rs.season_seed(SEED, later, second), old=SECOND)
    assert star in rs.held(rs.user_team(rolled_again))          # the user makes no move: he is still there
    know = rg.knowledge(rolled_again, later, third, seed=rs.season_seed(SEED, later, rolled_again))
    assert dict(off.keeper_options(rolled_again, later, know)[user.id])[star] == max(1, first_cost - 1)


def test_the_keepers_phase_refuses_the_season_and_the_draft():
    new, state = _in_keepers(ROUND)
    with pytest.raises(ValueError, match="Choose your keepers"):
        rg.advance(state, new, SECOND, SEED, "play")
    with pytest.raises(ValueError, match="draft is over"):
        rg.pick(state, new, SECOND, SEED, rs.user_team(state).roster[0])
    with pytest.raises(ValueError):
        rg.add_drop(state, new, SECOND, fakes.player_id("WR", 110), seed=SEED)
    assert FIRST.season + 1 == SECOND.season
