"""Replay League: refreshing a live league on the newest real weeks (services/replay_refresh.py).

POST /api/replay/games/{id}/refresh {download} answers {game, events: [], refreshed, download, started, message}:
the season rebuilt when new real weeks are usable (refreshed: {from_week, through}), else the background download
of them started (download: the PrepareStatus to poll on GET /seasons, started true; then POST again with download
false), else nothing changes (message says why). While a season import or a stats load is running nothing is
rebuilt (replay_data.exclusive): the status to poll comes back as `download` with started false (it is not this
league's download: once it ends, ask again), whatever was asked.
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
        old_from = settings.sim_from
        refreshed = polling = message = None
        with replay_data.exclusive() as free:           # no import or stats load may write while this reads
            if not free:
                polling = replay_data.busy_status(session, settings.season)
            elif (through := replay_refresh.usable_through(session, settings.season)) >= old_from:
                settings = replace(settings, sim_from=through + 1)
                blob, data = _build(session, settings, _sim_seed(), lambda s, new, seed: replay_refresh.rebuilt(
                    s, new, seed, old, old_from))
                replay_refresh.save(session, row, state, settings, through, blob, data)
                refreshed = {"from_week": old_from, "through": through}
        started = False
        if refreshed is None and polling is None:
            if download:
                polling = replay_data.start_prepare(settings.season, bind=session.get_bind(), results=True)
                started = polling.get("step") == "starting" and polling.get("season") == settings.season
            else:
                final = replay_refresh.results_through(session, settings.season) >= old_from
                message = (f"Week {old_from}'s games are final, but its projections or injury reports are not loaded "
                           "yet. Try again." if final else f"Week {old_from}'s NFL games are not final yet.")
        game = _game(row, settings, state, league_season(data, settings, state.carried), session)
        return {"game": views.summary(game), "events": [], "refreshed": refreshed, "download": polling,
                "started": started, "message": message}
