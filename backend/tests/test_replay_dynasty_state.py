"""Dynasty and keeper leagues' state: the new State fields round-trip, old saves load, the bench and IR bounds."""
import json
from dataclasses import replace

import pytest

import tests.replay_fakes as fakes
from services import replay_ir as ir, replay_slots, replay_state as rs
from services.replay_state import SeasonSummary, Standing


def test_the_offseason_fields_round_trip():
    state = replace(fakes.drafted_state(), phase="keepers", draft_kind="rookie", slots=((1, 3), (1, 1), (2, 3)),
                    history=(SeasonSummary(2021, 4, (Standing(4, 1, 9, 4, 1, 1501.25), Standing(1, 2, 8, 6, 0, 1400.0))),),
                    draft_round={11001: 1, 12005: 3}, carried=((19999, "Gone Guy", "WR"),), kept=(11001,))

    back = rs.state_from_json(rs.to_json(state))

    assert back == state
    assert back.draft_round[11001] == 1 and back.history[0].standings[0].points_for == 1501.25


def test_a_save_from_before_the_offseason_fields_loads_with_their_defaults():
    saved = json.loads(rs.to_json(fakes.drafted_state()))
    for name in ("draft_kind", "slots", "history", "draft_round", "carried", "kept"):
        saved.pop(name)

    old = rs.state_from_json(json.dumps(saved))

    assert (old.draft_kind, old.slots, old.history, dict(old.draft_round), old.carried, old.kept) == (
        "startup", (), (), {}, (), ())


def test_a_dynasty_bench_goes_to_18_and_any_other_to_10():
    assert fakes.fake_settings(mode="dynasty", bench=replay_slots.DYNASTY_BENCH_MAX).roster_size == 27
    assert (replay_slots.bench_max("dynasty"), replay_slots.bench_max("keeper"), replay_slots.bench_max("redraft")) == (
        18, 10, 10)
    with pytest.raises(ValueError, match="at most 18 bench"):
        fakes.fake_settings(mode="dynasty", bench=19)


def test_a_release_forgets_the_keeper_round():
    state = replace(fakes.drafted_state(), draft_round={fakes.player_id("RB", 1): 1})
    owner = next(t for t in state.teams if fakes.player_id("RB", 1) in t.roster)

    after = rs.release(state, fakes.fake_settings(), owner.id, fakes.player_id("RB", 1))

    assert dict(after.draft_round) == {}


def test_the_season_seed_is_the_games_own_until_a_later_season():
    settings, state = fakes.fake_settings(), fakes.drafted_state()
    later = replace(state, history=(SeasonSummary(fakes.SEASON, 1, ()),))

    assert rs.season_seed(5, settings, state) == rs.season_seed(5, settings, later) == 5
    nxt = replace(settings, season=fakes.SEASON + 1)
    assert rs.season_seed(5, nxt, later) != 5
    assert rs.season_seed(5, nxt, later) == rs.season_seed(5, nxt, later)


def test_a_second_ir_spot_takes_a_second_player():
    data = fakes.tagged(fakes.fake_season(), {(fakes.player_id("RB", 1), 3): fakes.Injury("O"),
                                              (fakes.player_id("RB", 2), 3): fakes.Injury("IR")})
    state = replace(fakes.drafted_state(), week=3)
    know = fakes.fake_knowledge(3, data=data)
    first = next(t for t in state.teams if fakes.player_id("RB", 1) in t.roster)
    moved = replace(first, roster=(*first.roster, fakes.player_id("RB", 2)))
    other = next(t for t in state.teams if fakes.player_id("RB", 2) in t.roster)
    state = rs.with_team(rs.with_team(state, replace(other, roster=tuple(
        p for p in other.roster if p != fakes.player_id("RB", 2)))), moved)

    one = ir.place(state, know, first.id, fakes.player_id("RB", 1), slots=2)
    two = ir.place(one, know, first.id, fakes.player_id("RB", 2), slots=2)

    assert rs.team(two, first.id).ir == (fakes.player_id("RB", 1), fakes.player_id("RB", 2))
    with pytest.raises(ValueError, match="IR slot is taken"):
        ir.place(one, know, first.id, fakes.player_id("RB", 2))
