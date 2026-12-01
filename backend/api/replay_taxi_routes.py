"""Replay League: the taxi squad (dynasty leagues; services/replay_taxi.py).

Shaped like the IR routes in replay_action_routes: each answers {game: Summary, events: Event[]} and runs
under the replay lock (`replay_routes.turn`); a refused move is a 422 with the engine's sentence.
"""
from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.orm import Session

from api.replay_action_routes import AtWeek, PlayerId
from api.replay_routes import GameId, turn
from database.db import get_session
from services import replay_game as rg

router = APIRouter(prefix="/api/replay/games/{game_id}/taxi")


class TaxiBody(AtWeek):
    player_id: int = PlayerId


class TaxiPlaceBody(TaxiBody):
    swap: int | None = Field(None, ge=1)            # a taxi player who comes up in his place (a full taxi squad)


class TaxiActivateBody(TaxiBody):
    drop: int | None = Field(None, ge=1)            # who goes when the active roster is full


@router.post("/place")
def taxi_place(game_id: GameId, body: TaxiPlaceBody, session: Session = Depends(get_session)) -> dict:
    """Move a rookie or second-year player from the active roster to an open taxi spot, or swap him with the taxi
    player `swap`, who comes up in his place."""
    with turn(session, game_id, body.week) as t:
        return t.done(rg.taxi_place(*t.args, body.player_id, body.swap, seed=t.seed))


@router.post("/activate")
def taxi_activate(game_id: GameId, body: TaxiActivateBody, session: Session = Depends(get_session)) -> dict:
    """Bring a player up from the taxi squad, dropping `drop` when the roster is full."""
    with turn(session, game_id, body.week) as t:
        return t.done(rg.taxi_activate(*t.args, body.player_id, body.drop, seed=t.seed))
