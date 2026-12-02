"""Replay League: a dynasty or keeper league's seasons (shapes in services/replay_views.py and
services/replay_views_offseason.py).

POST .../next-season        {game, events}: a complete league moves on to settings.season + 1 (its offseason: the
                            rookie draft up to the user's first pick, or the keepers phase). 422 for a redraft league,
                            a season not over, or a season that has not been played or simulated yet; 503 while the
                            next season's data is not loaded or a download is running. The live season is built and frozen as a new league's
                            is (simulated after its last real week), the future one simulated whole.
GET  .../keepers            the user's keeper choices (phase "keepers")
POST .../keepers            {player_ids}: the user's keepers -> {game, events}
GET  .../history            the user's finished seasons

A rollover saves the state, the settings, ReplayLeague.season and the frozen season (added, replaced, or deleted
when the new season is a plain replay) in one transaction, then caches the new season.
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.replay_routes import (
    GameId, _build, _game, _season_data, _sim_seed, ensure_dynasty, errors, game_lock, league_season, show, turn,
)
from database.db import get_session
from database.models import ReplayLeague, ReplaySeasonData
from services import (
    replay_blob, replay_data, replay_game as rg, replay_offseason, replay_pool, replay_state as rs, replay_views as views,
    replay_views_offseason as offseason_views, sim_setup,
)
from services.valuation import NoDataError

router = APIRouter(prefix="/api/replay/games/{game_id}")

MAX_KEEPERS_LISTED = 20             # the engine applies the league's own limit with a clear message


class KeepersBody(BaseModel):
    player_ids: list[int] = Field(default_factory=list, max_length=MAX_KEEPERS_LISTED)


def _next_kind(session: Session, season: int) -> tuple[str, int]:
    """(kind, last real week) of the season a league moves on to; ValueError when there is none yet."""
    try:
        return sim_setup.kind_of(session, season)
    except ValueError as exc:
        raise ValueError(replay_offseason.not_played(season)) from exc


def _store(session: Session, league_id: int, kind: str, through: int, blob: bytes | None) -> None:
    """The league's frozen season row in the session (committed with the state): added, replaced or deleted."""
    stored = session.get(ReplaySeasonData, league_id)
    if blob is None:
        if stored is not None:
            session.delete(stored)
            session.flush()
    elif stored is None:
        replay_blob.store(session, league_id, kind, through, blob)
    else:
        stored.kind = kind
        replay_blob.replace_season(session, league_id, through, blob)


@router.post("/next-season")
def next_season(game_id: GameId, session: Session = Depends(get_session)) -> dict:
    """The league's next season: its offseason, run up to the user's first decision."""
    with errors(), game_lock(game_id):
        row, settings, state = rs.load(session, game_id)
        if settings.mode not in replay_offseason.MULTI_SEASON:
            raise ValueError("A redraft league ends with its season: start a new league to play another.")
        if state.phase != "complete":
            raise ValueError("Finish this season before starting the next one.")
        season = settings.season + 1
        with replay_data.exclusive() as free:           # what it reads now is saved with the league for good
            if not free:
                raise NoDataError("Season data is being downloaded: start the offseason when that finishes.")
            return _roll(session, row, settings, state, season)


def _roll(session: Session, row: ReplayLeague, settings: rs.Settings, state: rs.State, season: int) -> dict:
    """`next_season`'s work, inside the league's lock and replay_data.exclusive()."""
    kind, through = _next_kind(session, season)
    sim_from = None if kind == sim_setup.REPLAY else through + 1 if kind == sim_setup.LIVE else 1
    new = replay_offseason.next_settings(settings, season, sim_from)
    if new.mode == "dynasty":
        ensure_dynasty(session, season, kind)
    old = _season_data(session, settings, row.id, state.carried)
    if sim_from is None:
        blob = None
        try:
            raw = replay_pool.load_season_data(session, season, new.scoring, new.scoring_rules, new.adp_format)
        except NoDataError as exc:
            raise NoDataError(f"Prepare the {season} season first: its data is not loaded yet.") from exc
    else:
        blob, raw = _build(session, new, _sim_seed())
    if new.mode == "dynasty" and 0 not in raw.experience.values():
        # no rookie list and no draft picks on record: the rookie draft would have no picks and pass unseen
        raise NoDataError(f"The {season} rookie class is not loaded: prepare the {season} season again.")
    fresh = rg.next_season(state, new, league_season(raw, new), rs.season_seed(row.seed, new, state), old=old)
    _store(session, row.id, kind, through, blob)
    row.season = season
    rs.save(session, row, fresh, new)
    if blob is None:
        replay_blob.forget(session, row.id)
    else:
        replay_blob.remember(session, row.id, raw)
    game = _game(row, new, fresh, league_season(raw, new, fresh.carried), session)
    return {"game": views.summary(game), "events": views.new_events(game, None)}


@router.get("/keepers")
def keepers(game_id: GameId, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, offseason_views.keepers)


@router.post("/keepers")
def choose_keepers(game_id: GameId, body: KeepersBody, session: Session = Depends(get_session)) -> dict:
    """The user's keepers (in order of preference); the CPUs choose and the keeper draft runs to the user's pick."""
    with turn(session, game_id) as t:
        return t.done(rg.choose_keepers(*t.args, body.player_ids, seed=t.seed))


@router.get("/history")
def history(game_id: GameId, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, offseason_views.history)
