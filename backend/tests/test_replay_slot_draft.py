"""The draft driven by State.slots (rookie and keeper drafts), the rookie draft's rules and a deep dynasty startup."""
from collections import Counter
from dataclasses import replace
from types import MappingProxyType

import pytest

import tests.replay_fakes as fakes
from services import replay_draft as rd, replay_rookie_draft as rookies, replay_state as rs, replay_values as rv

DATA = fakes.fake_season()


def _play_out(state, settings, data, seed):
    while (team := rd.on_the_clock(state, settings)) is not None:
        state = rd.make_pick(state, settings, data, rd.cpu_pick(state, settings, data, seed),
                             None if rs.team(state, team).is_user else team)
    return state


def test_an_empty_slots_tuple_is_the_snake():
    settings = fakes.fake_settings(teams=4)
    state = rd.new_game(settings, 1)

    assert [rd.slot(state, n) for n in range(1, 9)] == [(1, 1), (1, 2), (1, 3), (1, 4), (2, 4), (2, 3), (2, 2), (2, 1)]
    assert rd.total_picks(state, settings) == 4 * settings.rounds


def test_slots_say_who_picks_and_in_which_round():
    settings = fakes.fake_settings(teams=4)
    state = replace(rd.new_game(settings, 1), slots=((1, 3), (1, 1), (3, 3)))

    assert rd.total_picks(state, settings) == 3 and rd.on_the_clock(state, settings) == 3
    picked = rd.make_pick(state, settings, DATA, rd.cpu_pick(state, settings, DATA, 1), 3)
    assert picked.picks[0].round == 1 and rd.on_the_clock(picked, settings) == 1
    last = rd.make_pick(picked, settings, DATA, rd.cpu_pick(picked, settings, DATA, 1))
    assert rd.on_the_clock(last, settings) == 3
    done = rd.make_pick(last, settings, DATA, rd.cpu_pick(last, settings, DATA, 1), 3)
    assert done.picks[-1].round == 3 and rd.on_the_clock(done, settings) is None
    assert done.phase == "draft"                    # a slot draft's end is the orchestrator's, not finish_draft's


def test_a_rookie_draft_with_no_slots_has_no_pick():
    settings = fakes.fake_settings(teams=4)
    state = replace(rd.new_game(settings, 1), draft_kind="rookie")

    assert rd.total_picks(state, settings) == 0 and rd.on_the_clock(state, settings) is None


def _rookie_league(teams=4, rounds=3):
    """A drafted league of `teams` holding the season's top players, in a rookie draft of `rounds` rounds."""
    settings = fakes.fake_settings(teams=teams, mode="dynasty")
    drafted = fakes.drafted_state(settings)
    order = tuple(range(teams, 0, -1))
    slots = tuple((r, t) for r in range(1, rounds + 1) for t in order)
    return settings, replace(drafted, phase="draft", week=0, draft_kind="rookie", slots=slots, draft_order=order,
                             picks=())


def test_a_rookie_draft_takes_rookies_only_and_lets_rosters_run_over():
    settings, state = _rookie_league()
    veteran = next(p for p in DATA.players if DATA.experience.get(p) != 0 and p not in rs.rostered(state))
    with pytest.raises(ValueError, match="not a rookie"):
        rd.make_pick(state, settings, DATA, veteran, 4)

    done = _play_out(state, settings, DATA, 3)

    assert all(DATA.experience[pick.player_id] == 0 for pick in done.picks)
    assert all(len(team.roster) == settings.rounds + 3 for team in done.teams)


def test_cpus_take_the_best_rookies_by_rookie_adp_give_or_take_their_chaos():
    settings, state = _rookie_league()

    done = _play_out(state, settings, DATA, 3)

    pool = [p.player_id for p in rookies.rookie_pool(state, DATA.as_of(0))]
    taken = [pick.player_id for pick in done.picks]
    assert set(taken) <= set(pool[:len(taken) + 2 * settings.teams])
    assert sum(pool.index(pid) for pid in taken) < sum(range(len(taken))) + 3 * len(taken)


def test_cpus_take_every_listed_rookie_before_an_unlisted_one():
    """Real rookie lists are shorter than a 4-round draft: the unlisted rookies come after the listed ones."""
    full = DATA.as_of(0)
    settings = fakes.fake_settings(teams=6, mode="dynasty", rookie_rounds=3)
    state = replace(fakes.drafted_state(settings), phase="draft", draft_kind="rookie", picks=(),
                    slots=tuple((round_, team) for round_ in (1, 2, 3) for team in range(1, 7)))
    listed = {p.player_id: full.rookie_adp[p.player_id] for p in rookies.rookie_pool(state, full)[:8]}
    known = replace(full, rookie_adp=MappingProxyType(listed))

    taken: list[int] = []
    for _ in range(12):
        team = rs.team(state, rd.on_the_clock(state, settings))
        pid = rookies.cpu_pick(state, settings, known, 5, replace(team, is_user=False, chaos=0.4), len(taken) + 1)
        state = rs.with_team(replace(state, picks=(*state.picks, rs.Pick(len(taken) + 1, 1, team.id, pid))),
                             replace(team, roster=(*team.roster, pid)))
        taken.append(pid)

    assert set(listed) <= set(taken[:10]) and len(set(taken)) == 12


def test_the_rookie_pool_is_unrostered_rookies_by_rookie_adp():
    settings, state = _rookie_league()
    known = DATA.as_of(0)

    pool = rookies.rookie_pool(state, known)

    assert pool and all(known.experience[p.player_id] == 0 and p.player_id not in rs.rostered(state) for p in pool)
    ranks = [known.rookie_adp[p.player_id] for p in pool]
    assert ranks == sorted(ranks)
    assert rd.available(state, DATA)[:5] == pool[:5]


def test_the_user_autopick_in_a_rookie_draft_is_the_top_rookie_left():
    settings, state = _rookie_league()
    state = replace(state, slots=((1, settings.draft_slot), *state.slots))

    picked = rd.autopick_user(state, settings, DATA, 0)

    assert picked.picks[0].player_id == rookies.rookie_pool(state, DATA.as_of(0))[0].player_id


def test_a_keeper_league_records_each_picks_round():
    settings = fakes.fake_settings(teams=4, mode="keeper")
    state = rd.new_game(settings, 1)

    picked = rd.make_pick(state, settings, DATA, rd.cpu_pick(state, settings, DATA, 1))

    assert dict(picked.draft_round) == {picked.picks[0].player_id: 1}
    redraft = fakes.fake_settings(teams=4)
    assert dict(rd.make_pick(state, redraft, DATA, rd.cpu_pick(state, redraft, DATA, 1)).draft_round) == {}


@pytest.mark.parametrize("starters", [None, {"QB": 1, "RB": 2, "WR": 2, "TE": 1, "FLEX": 1}])
def test_a_deep_dynasty_startup_completes_with_legal_rosters(starters):
    """12 teams x 25-27 players: the fake pool (90 backs, 120 receivers) runs out of backs and receivers before the caps
    are met, so the last picks fall back to any legal position."""
    settings = fakes.fake_settings(mode="dynasty", bench=18, **({"starters": starters} if starters else {}))

    state = rd.run_cpu_picks(_play_out(rd.new_game(settings, 2), settings, DATA, 2), settings, DATA, 2)

    assert state.phase == "open" and len(state.picks) == 12 * settings.rounds
    for team in state.teams:
        mine = [DATA.players[pid].position for pid in team.roster]
        assert len(mine) == settings.rounds and rv.can_field_lineup(mine, settings)
    if starters:
        assert not Counter(DATA.players[p.player_id].position for p in state.picks) & Counter({"K": 1, "DST": 1})
