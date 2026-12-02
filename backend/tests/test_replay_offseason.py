"""Between two seasons of a dynasty league (services/replay_offseason.py): the rookie draft's order and lottery, the
rollover's resets, carried players, the cut-down, and no hindsight. Engine level, on two fake seasons."""
from collections import Counter
from dataclasses import replace
from functools import lru_cache

import pytest

import tests.replay_fakes as fakes
from services import replay_game as rg, replay_offseason as off, replay_state as rs
from services.replay_state import SeasonSummary, Standing

SEED = 3
FIRST = fakes.fake_season()
SECOND = fakes.next_season(FIRST)


def small(**overrides) -> rs.Settings:
    """Six teams, a three-week regular season and a four-team bracket: a season in seconds."""
    return fakes.fake_settings(**{"teams": 6, "regular_season_weeks": 3, "playoff_teams": 4, "trade_deadline_week": 2,
                                  "mode": "dynasty", **overrides})


def play_season(state: rs.State, settings: rs.Settings, data, seed: int) -> rs.State:
    """The rest of a season: any draft auto-picked, any cut-down made from the end of the roster, every week played."""
    if state.phase == "draft":
        state = rg.auto_draft(state, settings, data, seed)
    while state.phase == "cutdown":
        state = rg.drop(state, settings, data, rs.user_team(state).roster[-1], seed=seed)
    while state.phase != "complete":
        state = rg.advance(state, settings, data, seed, "wednesday" if state.phase == "waivers" else "play")
    return state


@lru_cache(maxsize=4)
def complete(settings: rs.Settings) -> rs.State:
    """A first season played to the end."""
    return play_season(rg.create_game(settings, FIRST, SEED), settings, FIRST, SEED)


def rolled(settings: rs.Settings, data=SECOND, state: rs.State | None = None) -> tuple[rs.Settings, rs.State]:
    state = state or complete(settings)
    new = off.next_settings(settings, data.season, None)
    return new, rg.next_season(state, new, data, rs.season_seed(SEED, new, state), old=FIRST)


def with_places(state: rs.State, places: dict[int, int], wins: dict[int, int] | None = None) -> rs.State:
    """Last season's final places; regular-season wins as the places imply unless given."""
    wins = wins or {team: len(places) - place for team, place in places.items()}
    rows = tuple(Standing(team, place, wins[team], len(places) - wins[team], 0, 100.0) for team, place in places.items())
    return replace(state, history=(SeasonSummary(fakes.SEASON, min(places, key=places.get), rows),))


# ---------------- the order ----------------

def test_the_rookie_order_is_reverse_standings_with_the_champion_last():
    settings = small()
    state = with_places(fakes.drafted_state(settings), {1: 3, 2: 6, 3: 1, 4: 5, 5: 2, 6: 4})

    slots = off.rookie_slots(state, settings, SEED)

    order = [2, 4, 6, 1, 5, 3]
    assert slots == tuple((r, t) for r in range(1, settings.rookie_rounds + 1) for t in order)
    assert off.draft_slots(state, settings, SEED) == slots


def test_the_non_playoff_teams_pick_by_record_whatever_the_consolation_games_did():
    """Team 2 had the worst record but won the consolation pool (place 5): it still picks first, so nobody gains a
    pick by losing a consolation game, and the price of its pick is known once the regular season ends."""
    settings = small()
    state = with_places(fakes.drafted_state(settings), {1: 3, 2: 5, 3: 1, 4: 6, 5: 2, 6: 4},
                        wins={1: 2, 2: 0, 3: 3, 4: 1, 5: 3, 6: 2})

    order = [team for round_, team in off.rookie_slots(state, settings, SEED) if round_ == 1]

    assert order == [2, 4, 6, 1, 5, 3]


def test_the_lottery_draws_only_the_non_playoff_teams_worst_most_likely():
    settings = small(teams=10, playoff_teams=4, rookie_order="lottery")
    places = {team: team for team in range(1, 11)}                  # team 10 is last
    state = with_places(fakes.drafted_state(settings), places)

    firsts, orders = Counter(), set()
    for seed in range(600):
        order = [team for round_, team in off.rookie_slots(state, settings, seed) if round_ == 1]
        assert order[6:] == [4, 3, 2, 1]                            # playoff teams by place, champion last
        firsts[order[0]] += 1
        orders.add(tuple(order[:6]))

    assert set(firsts) <= {5, 6, 7, 8, 9, 10} and len(orders) > 50
    # weights 6..1 for the six non-playoff teams, worst first: the worst picks first 6 / 21 of the time
    assert firsts[10] / 600 == pytest.approx(6 / 21, abs=0.06) and firsts[5] / 600 == pytest.approx(1 / 21, abs=0.03)
    assert firsts[10] > firsts[8] > firsts[5]


# ---------------- the rollover ----------------

def test_a_rollover_resets_the_season_and_keeps_the_teams():
    settings = small()
    done = complete(settings)
    new, state = rolled(settings)

    assert (state.phase, state.draft_kind, new.season, state.week) in (("draft", "rookie", fakes.SEASON + 1, 0),)
    assert state.history == done.history and state.history[-1].season == fakes.SEASON
    assert (state.results, state.schedule, state.offers, state.claims, state.locked, state.chat, state.shops) == (
        (),) * 7
    assert state.lineup is None and state.champion is None and dict(state.traded) == {} and state.next_id > 1
    assert [(t.id, t.name, t.persona) for t in state.teams] == [(t.id, t.name, t.persona) for t in done.teams]
    before = {t.id: set(rs.held(t)) for t in done.teams}
    assert all(before[t.id] <= set(t.roster) and not t.ir for t in state.teams)
    assert all(SECOND.experience[pick.player_id] == 0 for pick in state.picks)
    assert len(state.slots) == 6 * settings.rookie_rounds


def test_the_rookie_draft_then_the_cut_down_then_week_one():
    settings = small()
    new, state = rolled(settings)

    drafted = rg.auto_draft(state, new, SECOND, rs.season_seed(SEED, new, state))

    assert drafted.phase == "cutdown"
    assert all(len(t.roster) == new.roster_size for t in drafted.teams if not t.is_user)
    over = off.over_limit(drafted, new)
    assert over == settings.rookie_rounds
    seed = rs.season_seed(SEED, new, drafted)
    for n in range(over):
        with pytest.raises(ValueError, match="Cut your roster"):
            rg.advance(drafted, new, SECOND, seed, "play")
        drafted = rg.drop(drafted, new, SECOND, rs.user_team(drafted).roster[0], seed=seed)
        assert drafted.phase == ("cutdown" if n < over - 1 else "open")
    assert drafted.week == 1 and len(drafted.schedule) == new.regular_season_weeks
    assert drafted.waiver_order[0] == drafted.history[-1].standings[-1].team_id       # last place gets first claim


def test_a_cpu_never_cuts_his_only_kicker():
    settings = small()
    new, state = rolled(settings)
    drafted = rg.auto_draft(state, new, SECOND, rs.season_seed(SEED, new, state))

    for team in drafted.teams:
        if not team.is_user:
            positions = Counter(SECOND.players[pid].position for pid in team.roster)
            assert positions["K"] >= 1 and positions["DST"] >= 1 and positions["QB"] >= 1


def test_a_held_player_missing_from_the_new_pool_is_carried_with_no_adp_and_a_zero_projection():
    settings = small()
    done = complete(settings)
    gone = rs.user_team(done).roster[0]
    retired = replace(SECOND, players={pid: p for pid, p in SECOND.players.items() if pid != gone},
                      projected={k: v for k, v in SECOND.projected.items() if k[0] != gone})

    new, state = rolled(settings, retired)

    name = FIRST.players[gone]
    assert state.carried == ((gone, name.name, name.position),)
    assert gone in rs.user_team(state).roster
    data = off.with_carried(retired, state.carried)
    assert data is off.with_carried(retired, state.carried)                  # cached: identity caches hit
    assert data.players[gone].adp is None and data.projection(gone, 1) == 0.0
    assert gone in data.as_of(0).players
    assert off.with_carried(retired, ()) is retired


def test_a_carried_player_who_plays_later_keeps_his_record_and_gets_the_zero_week_one():
    late = max(pid for pid, p in SECOND.players.items() if p.adp is None and p.position == "WR")
    data = replace(SECOND, projected={k: v for k, v in SECOND.projected.items() if not (k[0] == late and k[1] <= 2)})
    assert late in data.players and late not in data.as_of(0).players

    carried = off.with_carried(data, ((late, "Somebody Else", "WR"),))

    assert carried.players[late] == data.players[late] and carried.projection(late, 1) == 0.0
    assert carried.projected[(late, 5)] == data.projected[(late, 5)]


def test_a_redraft_league_never_rolls_over():
    settings = small(mode="redraft")
    with pytest.raises(ValueError, match="redraft league ends"):
        rolled(settings)
    assert complete(settings).history == ()


def test_a_season_not_over_cannot_roll_over():
    settings = small()
    new = off.next_settings(settings, SECOND.season, None)
    with pytest.raises(ValueError, match="Finish this season"):
        rg.next_season(fakes.drafted_state(settings), new, SECOND, SEED, old=FIRST)


def test_next_settings_plays_full_seasons_after_a_jump_in():
    settings = small(start_week=2, sim_from=4, live_only=True)

    live = off.next_settings(settings, 2027, 6)
    future = off.next_settings(settings, 2027, 1)

    assert (live.season, live.start_week, live.sim_from, live.live_only) == (2027, 1, 6, True)
    assert (future.sim_from, future.live_only) == (1, False)
    assert off.next_settings(settings, 2027, None).live_only is False


# ---------------- no hindsight ----------------

def test_the_offseason_is_identical_when_the_new_seasons_games_are_different():
    """What the draft knows (week 1's projections, the preseason tags) stays; every game and later week changes."""
    settings = small()
    changed = fakes.future_changed(SECOND, after_week=1)         # week 1's projections and preseason tags are known

    new, one = rolled(settings)
    _, two = rolled(settings, changed)
    seed = rs.season_seed(SEED, new, one)

    assert one == two
    assert rg.auto_draft(one, new, SECOND, seed) == rg.auto_draft(two, new, changed, seed)
