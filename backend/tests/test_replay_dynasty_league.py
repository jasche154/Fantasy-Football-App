"""A dynasty league played through two rollovers and a keeper league through one (engine level), and what the views
show in every phase between seasons, without hindsight."""
from functools import lru_cache

import pytest

import tests.replay_fakes as fakes
from services import (
    replay_game as rg, replay_offseason as off, replay_state as rs, replay_views as views,
    replay_views_league as league_views, replay_views_offseason as offseason_views,
)
from tests.test_replay_offseason import FIRST, SECOND, SEED, complete, play_season, rolled, small

THIRD = fakes.next_season(SECOND)
DYNASTY = small()
KEEPER = small(mode="keeper", keeper_cost="round")
AVAILABLE = {"season": SECOND.season, "available": True, "reason": None}


def game(settings, state, data, following=None) -> views.Game:
    data = off.with_carried(data, state.carried)
    return views.Game(1, "Dynasty", settings, state, data, "2026-01-01T00:00:00",
                      rs.season_seed(SEED, settings, state), None, following)


@lru_cache(maxsize=2)
def three_seasons():
    """(settings, state, data) of each season's end: a dynasty league played 2021, 2022 and 2023."""
    ends = [(DYNASTY, complete(DYNASTY), FIRST)]
    for data in (SECOND, THIRD):
        settings, state, old = ends[-1]
        new = off.next_settings(settings, data.season, None)
        seed = rs.season_seed(SEED, new, state)
        ends.append((new, play_season(rg.next_season(state, new, data, seed, old=old), new, data, seed), data))
    return ends


def test_a_dynasty_league_plays_three_seasons_and_keeps_its_teams():
    ends = three_seasons()

    last = ends[-1][1]
    assert [h.season for h in last.history] == [fakes.SEASON, fakes.SEASON + 1, fakes.SEASON + 2]
    assert all(h.champion == h.standings[0].team_id and len(h.standings) == 6 for h in last.history)
    assert [s.season for s, _, _ in ends] == [2021, 2022, 2023]
    first_names = [t.name for t in ends[0][1].teams]
    assert all([t.name for t in state.teams] == first_names for _, state, _ in ends)
    schedules = {state.results[0].matchups for _, state, _ in ends}
    assert len(schedules) > 1                                           # each season its own schedule
    user = [rs.user_team(state) for _, state, _ in ends]
    assert set(user[0].roster) & set(user[2].roster)                    # players kept for good


def test_the_summary_through_the_offseason():
    done = complete(DYNASTY)
    over = views.summary(game(DYNASTY, done, FIRST, AVAILABLE))
    assert over["next_action"] == {"step": "next_season", "label": f"Start the {SECOND.season} offseason"}
    assert over["next_season"] == AVAILABLE and over["seasons_played"] == 1 and over["draft"] is None
    waiting = {"season": SECOND.season, "available": False, "reason": off.not_played(SECOND.season)}
    assert views.summary(game(DYNASTY, done, FIRST, waiting))["next_action"]["step"] == "done"
    unprepared = {**waiting, "reason": "Prepare the 2022 season first."}
    assert views.summary(game(DYNASTY, done, FIRST, unprepared))["next_action"]["step"] == "next_season"

    new, drafting = rolled(DYNASTY)
    shown = views.summary(game(new, drafting, SECOND))
    assert shown["draft"] == {"kind": "rookie", "rounds": DYNASTY.rookie_rounds, "linear": True}
    assert shown["next_action"]["step"] == "pick" and shown["matchup"] is None and shown["next_season"] is None
    assert shown["season"] == SECOND.season and shown["settings"]["mode"] == "dynasty"

    cutting = rg.auto_draft(drafting, new, SECOND, rs.season_seed(SEED, new, drafting))
    cut = views.summary(game(new, cutting, SECOND))
    assert cut["phase"] == "cutdown" and cut["next_action"] == {"step": "cut", "label": "Cut 4 players"}
    assert cut["matchup"] is None and cut["trades_open"] is False


def test_the_redraft_summary_ends_with_its_season():
    settings = small(mode="redraft")
    shown = views.summary(game(settings, complete(settings), FIRST))
    assert shown["next_action"]["step"] == "done" and shown["next_season"] is None and shown["seasons_played"] == 0


def test_the_rookie_draft_board_is_the_rookie_pool_by_rookie_adp():
    new, drafting = rolled(DYNASTY)
    board = views.draft(game(new, drafting, SECOND), limit=200)

    ids = [row["player"]["id"] for row in board["results"]]
    assert ids and all(SECOND.experience[pid] == 0 for pid in ids)
    assert [SECOND.rookie_adp[pid] for pid in ids] == sorted(SECOND.rookie_adp[pid] for pid in ids)
    assert board["rounds"] == DYNASTY.rookie_rounds and board["total_picks"] == len(drafting.slots)
    assert board["overall"] == len(drafting.picks) + 1 and board["is_user_turn"]
    assert board["order"][0]["team_id"] == drafting.slots[0][1]
    assert sum(len(v) for v in board["roster"].values()) == len(rs.user_team(drafting).roster)


def test_the_keepers_screen_and_the_history():
    new, state = rolled(KEEPER)
    shown = game(new, state, SECOND)

    summary = views.summary(shown)
    assert summary["next_action"] == {"step": "keepers", "label": "Choose your keepers"}
    assert league_views.schedule(shown)["results"] == [] and summary["matchup"] is None
    page = offseason_views.keepers(shown)
    assert page["limit"] == KEEPER.keepers and page["cost"] == "round"
    assert {row["player"]["id"] for row in page["results"]} == set(rs.held(rs.user_team(state)))
    assert all(1 <= row["cost_round"] <= new.rounds and row["kept"] is False for row in page["results"])
    values = [row["value"] for row in page["results"]]
    assert values == sorted(values, reverse=True)

    history = offseason_views.history(shown)["results"]
    line = next(row for row in state.history[-1].standings if row.team_id == rs.user_team(state).id)
    assert history == [{"season": fakes.SEASON, "champion": views.team_ref(shown, rs.team(state, state.history[-1].champion)),
                        "place": line.place, "wins": line.wins, "losses": line.losses, "ties": line.ties,
                        "points_for": line.points_for}]
    with pytest.raises(ValueError, match="between seasons"):
        offseason_views.keepers(game(DYNASTY, complete(DYNASTY), FIRST))


def test_offseason_views_show_nothing_of_the_new_seasons_games():
    changed = fakes.future_changed(SECOND, after_week=1)
    for settings in (DYNASTY, KEEPER):
        new, state = rolled(settings)
        real, other = game(new, state, SECOND), game(new, state, changed)
        assert views.summary(real) == views.summary(other)
        if state.phase == "draft":
            assert views.draft(real, limit=200) == views.draft(other, limit=200)
        else:
            assert offseason_views.keepers(real) == offseason_views.keepers(other)
        assert offseason_views.history(real) == offseason_views.history(other)
