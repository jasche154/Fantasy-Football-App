"""Replay League season data: a player's position is the one his first FantasyPros page of the season gives
(replay_expert_ranks), not today's players.position; without a page that season he keeps players.position."""
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, delete, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from database.models import Base, Player, ReplayExpertRank
from services import replay_draft, replay_pool, replay_values as rv, replay_views
from tests import replay_fakes as fakes

MOVED = fakes.player_id("WR", 10)          # a receiver that season, a tight end in today's players table
UNPAGED = fakes.player_id("RB", 40)        # no page that season: keeps the stored position
LATE_MOVE = fakes.player_id("WR", 12)      # his pages switch to TE in week 9: weeks before never hear of it
LATE_WEEK = 9


@pytest.fixture(scope="module")
def loaded():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        fakes.seed_db(session, fakes.fake_season())
        session.execute(update(Player).where(Player.id == MOVED).values(position="TE"))
        session.execute(update(Player).where(Player.id == UNPAGED).values(position="WR"))
        session.execute(delete(ReplayExpertRank).where(ReplayExpertRank.player_id == UNPAGED))
        late = fakes.sunday(fakes.SEASON, LATE_WEEK) - timedelta(days=3)
        session.execute(update(ReplayExpertRank).where(ReplayExpertRank.player_id == LATE_MOVE,
                                                       ReplayExpertRank.scrape_date >= late.isoformat())
                        .values(position="TE"))
        session.commit()
        replay_pool.clear_cache()
        yield replay_pool.load_season_data(session, fakes.SEASON, "half")
    replay_pool.clear_cache()
    engine.dispose()


def test_a_player_takes_his_season_position_over_todays(loaded):
    assert loaded.players[MOVED].position == "WR"


def test_a_player_without_a_page_that_season_keeps_the_stored_position(loaded):
    assert loaded.players[UNPAGED].position == "WR"


def test_a_later_page_move_never_reaches_the_season_position(loaded):
    assert loaded.players[LATE_MOVE].position == "WR"


def test_the_moved_player_keeps_his_expert_ranks(loaded):
    data = fakes.fake_season()

    mine = {key: rank for key, rank in loaded.expert_ranks.items() if key[0] == MOVED}

    assert mine and mine == {key: rank for key, rank in data.expert_ranks.items() if key[0] == MOVED}


def test_the_draft_board_and_player_ref_show_the_season_position(loaded):
    state = replay_draft.new_game(fakes.fake_settings(), 0)
    knowledge = rv.knowledge(loaded, rv.league_settings(fakes.fake_settings()), 1, 17)

    board = {player.player_id: player.position for player in replay_draft.board(state, loaded)}

    assert board[MOVED] == "WR"
    assert replay_views.player_ref(knowledge.by_id[MOVED])["position"] == "WR"
