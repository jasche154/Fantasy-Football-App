"""Replay League: refreshing a live league on the newest real weeks (services/replay_refresh.py).

POST /api/replay/games/{id}/refresh {download} answers {game, events: [], refreshed, download, message}: the
season rebuilt when new real weeks are usable (refreshed: {from_week, through}), else the background download of
them started (download: the PrepareStatus to poll on GET /seasons; then POST again with download false), else
nothing changes (message says why). While a season download is running nothing is rebuilt: its status comes back
as `download`, whatever was asked.
"""
from dataclasses import replace

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.replay_routes import GameId, _build, _game, _raw_season, _sim_seed, errors, game_lock, league_season
from database.db import get_session
from services import replay_data, replay_refresh, replay_state as rs, replay_views as views

router = APIRouter(prefix="/api/replay/games/{game_id}")


class RefreshBody(BaseModel):
    download: bool = True               # nothing new yet: fetch the newest results and replay tables


@router.post("/refresh")
def refresh(game_id: GameId, body: RefreshBody | None = None, session: Session = Depends(get_session)) -> dict:
    """Rebuild the league's season with every real week usable now (a fresh sim seed), when it has played no
    simulated week yet. 422 with the reason when it can't."""
    download = body.download if body else True
    with errors(), game_lock(game_id):
        row, settings, state = rs.load(session, game_id)
        data = old = _raw_season(session, settings, row.id)        # as stored: the rebuild carries it over
        problem = replay_refresh.problem(settings, state, old.last_week)
        if problem:
            raise ValueError(problem)
        old_from, through = settings.sim_from, replay_refresh.usable_through(session, settings.season)
        refreshed = started = message = None
        running = replay_data.status(session)
        if running and running.get("status") == "running":      # never rebuild on half-loaded tables: poll it
            started = running
        elif through >= old_from:
            settings = replace(settings, sim_from=through + 1)
            blob, data = _build(session, settings, _sim_seed(), lambda s, new, seed: replay_refresh.rebuilt(
                s, new, seed, old, old_from))
            replay_refresh.save(session, row, state, settings, through, blob, data)
            refreshed = {"from_week": old_from, "through": through}
        elif download:
            started = replay_data.start_prepare(settings.season, bind=session.get_bind(), results=True)
        else:
            final = replay_refresh.results_through(session, settings.season) >= old_from
            message = (f"Week {old_from}'s games are final, but its projections or injury reports are not loaded "
                       "yet. Try again." if final else f"Week {old_from}'s NFL games are not final yet.")
        game = _game(row, settings, state, league_season(data, settings, state.carried), session)
        return {"game": views.summary(game), "events": [], "refreshed": refreshed, "download": started,
                "message": message}
