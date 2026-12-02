"""Replay League: seasons, saved games and every screen of a game (the user's actions are in
api/replay_action_routes.py). Response shapes are documented at the top of services/replay_views.py.

Every change to a game runs load -> engine -> save under the replay lock (`turn`, `game_lock`), so two
overlapping requests can never lose a write or play a week twice. The lock is never evicted (unlike
build_locks.key_lock, whose bounded dict can hand two requests different locks for one key).
"""
import logging
import secrets
import threading
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from api.deps import DbId, Scoring
from database.db import get_session
from database.models import Player, ReplayLeague
from services import (
    replay_adp_format, replay_blob, replay_data, replay_dynasty, replay_dynasty_data, replay_game as rg, replay_live, replay_offseason,
    replay_pool, replay_scoring, replay_slots, replay_state as rs, replay_views as views,
    replay_views_league as league_views, sim_setup,
)
from services.replay_pool import SeasonData
from services.replay_state import Settings, State
from services.valuation import NoDataError

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/replay")

MAX_SEED = 2 ** 31 - 1
MAX_NAME_LENGTH = 60
Limit = Query(views.DEFAULT_PAGE, ge=1, le=views.MAX_PAGE)
Offset = Query(0, ge=0)
Week = Query(None, ge=0, le=22)
TeamId = Query(None, ge=1)
GameId = DbId

_GAME_LOCK = threading.Lock()


def game_lock(game_id: int) -> threading.Lock:
    """The lock a change to a replay game runs under. shortcut: one lock for every game (single-user app);
    key it by game id (in a dict that never evicts) if games ever need to change in parallel."""
    return _GAME_LOCK


@contextmanager
def errors() -> Iterator[None]:
    """Domain errors as HTTP: an unknown game or player 404, season data not loaded 503, bad input 422, a saved
    season that can't be decoded 500 (the server's fault, with the reason; GET /games still lists the league, so
    it can be deleted)."""
    try:
        yield
    except rs.ReplayNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except replay_blob.UnreadableSeason as exc:
        raise HTTPException(500, f"{exc} Delete this league to start another.") from exc
    except NoDataError as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _raw_season(session: Session, settings: Settings, league_id: int) -> SeasonData:
    """The season as stored: a simulated league's frozen season (replay_blob), else the past season with its
    scoring and its ADP list (replay_adp_format)."""
    if settings.sim_from is not None:
        return replay_blob.load(session, league_id)
    return replay_pool.load_season_data(session, settings.season, settings.scoring, settings.scoring_rules,
                                        settings.adp_format)


def league_season(data: SeasonData, settings: Settings, carried: tuple = ()) -> SeasonData:
    """The season as this league plays it: priced its way (replay_dynasty.for_league), with the players it carried
    over from earlier seasons (replay_offseason.with_carried)."""
    return replay_offseason.with_carried(replay_dynasty.for_league(data, settings), carried)


def _season_data(session: Session, settings: Settings, league_id: int, carried: tuple = ()) -> SeasonData:
    """The season as this league sees it (`league_season` of `_raw_season`)."""
    return league_season(_raw_season(session, settings, league_id), settings, carried)


def next_status(session: Session, settings: Settings, state: State) -> dict | None:
    """Summary.next_season: {season, available, reason} for a complete dynasty or keeper league, else None."""
    if state.phase != "complete" or settings.mode not in replay_offseason.MULTI_SEASON:
        return None
    season = settings.season + 1
    try:
        kind, through = sim_setup.kind_of(session, season)
    except ValueError:
        return {"season": season, "available": False, "reason": replay_offseason.not_played(season)}
    if kind == sim_setup.FUTURE:
        reason = sim_setup.future_problem(session, season)
    else:
        ready = replay_pool.readiness(session, season, through or None)["ready"]
        reason = None if ready else f"Prepare the {season} season first."
    return {"season": season, "available": reason is None, "reason": reason}


def _game(row: ReplayLeague, settings: Settings, state: State, data: SeasonData,
          session: Session | None = None) -> views.Game:
    """The views' Game; with a `session`, a complete dynasty or keeper league knows whether its next season can
    start (Summary.next_season)."""
    following = next_status(session, settings, state) if session is not None else None
    return views.Game(row.id, row.name, settings, state, data, row.updated_at.isoformat(),
                      rs.season_seed(row.seed, settings, state), row.created_at.isoformat(), following)


def open_game(session: Session, game_id: int) -> views.Game:
    row, settings, state = rs.load(session, game_id)
    return _game(row, settings, state, _season_data(session, settings, row.id, state.carried), session)


def show(session: Session, game_id: int, build: Callable[[views.Game], dict]) -> dict:
    with errors():
        return build(open_game(session, game_id))


@dataclass(frozen=True)
class Turn:
    """One change to a game, in progress under its lock."""
    session: Session
    row: ReplayLeague
    settings: Settings
    state: State
    data: SeasonData                        # the full season: for the engine only

    @property
    def args(self) -> tuple[State, Settings, SeasonData]:
        return self.state, self.settings, self.data

    @property
    def seed(self) -> int:
        """The season's seed (rs.season_seed: the game's own in its first season)."""
        return rs.season_seed(self.row.seed, self.settings, self.state)

    def done(self, state: State, **extras) -> dict:
        """Save the new state and answer {game, events, ...extras}; a callable extra gets the new Game."""
        if state is not self.state:
            rs.save(self.session, self.row, state)
        game = _game(self.row, self.settings, state, self.data, self.session)
        return {"game": views.summary(game), "events": views.new_events(game, self.state),
                **{key: value(game) if callable(value) else value for key, value in extras.items()}}


@contextmanager
def turn(session: Session, game_id: int, week: int | None = None, overall: int | None = None) -> Iterator[Turn]:
    """The game loaded under its lock. `week` is the week the caller believes it is, `overall` the draft
    pick it believes is on the clock: 409 when either is given and wrong. Nothing changes once the season is over."""
    with errors(), game_lock(game_id):
        row, settings, state = rs.load(session, game_id)
        if state.phase == "complete":
            raise ValueError("This season is over.")
        if week is not None and week != state.week:
            raise HTTPException(409, f"This league is in week {state.week}, not week {week}. Reload it.")
        if overall is not None and overall != len(state.picks) + 1:
            raise HTTPException(409, f"The draft is at pick {len(state.picks) + 1}, not pick {overall}. Reload it.")
        data = _season_data(session, settings, row.id, state.carried)
        yield Turn(session, row, settings, state, data)


# ---------------- seasons ----------------

@router.get("/seasons")
def seasons(session: Session = Depends(get_session)) -> dict:
    """Which past seasons can be played, the simulated ones (live, future), and the season import that is running."""
    year = replay_live.year(session)                    # read once: every answer below needs it
    return {"results": [replay_pool.readiness(session, season) for season in year.seasons],
            "simulated": sim_setup.simulated(session, year), "prepare": replay_data.status(session)}


@router.post("/seasons/{season}/prepare")
def prepare_season(season: int, force: bool = False, session: Session = Depends(get_session)) -> dict:
    """Import a season's data in the background; poll GET /seasons. One import runs at a time."""
    with errors():
        return replay_data.start_prepare(season, bind=session.get_bind(), force=force)


# ---------------- games ----------------

class RulesBody(BaseModel):
    """A league's custom key settings (replay_scoring.ScoringRules): each bound + step allows exactly its values
    there (TE_PREMIUMS 0/0.5/1, PASS_TDS 4/6, TURNOVERS -2/-1); replay_scoring.problem checks them again."""
    reception: float = Field(..., ge=0, le=replay_scoring.RECEPTION_MAX, multiple_of=replay_scoring.RECEPTION_STEP)
    te_premium: float = Field(0.0, ge=min(replay_scoring.TE_PREMIUMS), le=max(replay_scoring.TE_PREMIUMS),
                              multiple_of=0.5)
    pass_td: float = Field(replay_scoring.BASE_PASS_TD, ge=min(replay_scoring.PASS_TDS),
                           le=max(replay_scoring.PASS_TDS), multiple_of=2)
    turnover: float = Field(replay_scoring.BASE_TURNOVER, ge=min(replay_scoring.TURNOVERS),
                            le=max(replay_scoring.TURNOVERS), multiple_of=1)


BLANK_LETTERS = frozenset("\u115f\u1160\u3164\uffa0\u2800")   # letters that display as nothing (Hangul fillers, Braille blank)
BLANK_MARKS = frozenset("\u034f\u17b4\u17b5")                 # marks that display as nothing (grapheme joiner, Khmer)
ZWJ = "\u200d"                                                 # joins two emoji: kept only between two of them
EMOJI_RANGES = ((0x1F000, 0x1FFFF), (0x2300, 0x23FF), (0x2600, 0x27BF), (0x2B00, 0x2BFF))


def _invisible(ch: str) -> bool:
    # Cc control, Cf format (bidi, zero-width), Cs surrogate, Co private use; not Cn: an emoji newer than this
    # runtime's Unicode data is unassigned to it, not invisible
    return ch in BLANK_LETTERS or ch in BLANK_MARKS or unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp")


def _emoji(ch: str | None) -> bool:
    return ch is not None and any(low <= ord(ch) <= high for low, high in EMOJI_RANGES)


def _selector(ch: str) -> bool:
    return 0xFE00 <= ord(ch) <= 0xFE0F or 0xE0100 <= ord(ch) <= 0xE01EF


def clean_name(name: str | None) -> str | None:
    """A league name without control, format (bidi overrides, zero-width), line or paragraph separators, blank
    letters or marks with nothing to sit on: a zero-width joiner stays only between two emoji (never beside another
    joiner), a variation selector only after an emoji, another combining mark only after a visible character.
    Blank afterwards: the default name is used."""
    if name is None:
        return None
    kept: list[str] = []
    for n, ch in enumerate(name):
        before, after = (kept[-1] if kept else None), (name[n + 1] if n + 1 < len(name) else None)
        if ch == ZWJ:                                   # the emoji before may carry a selector (the rainbow flag)
            base = next((c for c in reversed(kept) if not _selector(c)), None)
            keep = (n == 0 or name[n - 1] != ZWJ) and _emoji(base) and _emoji(after)   # never a run of joiners
        elif _invisible(ch):
            keep = False
        elif _selector(ch):
            keep = _emoji(before)
        elif unicodedata.category(ch) in ("Mn", "Me"):
            keep = before is not None and not before.isspace() and before != ZWJ
        else:
            keep = True
        if keep:
            kept.append(ch)
    return "".join(kept).strip()


class CreateBody(BaseModel):
    season: int | Literal["random"]
    name: str | None = Field(None, max_length=MAX_NAME_LENGTH)

    @field_validator("name")
    @classmethod
    def _visible(cls, name: str | None) -> str | None:
        return clean_name(name)
    teams: int = Field(12, ge=min(rs.VALID_TEAMS), le=max(rs.VALID_TEAMS))
    playoff_end_week: Literal[16, 17, 18] = 17            # the championship week
    playoff_teams: int | None = Field(None, ge=rs.PLAYOFF_TEAMS_RANGE[0], le=rs.PLAYOFF_TEAMS_RANGE[1])  # None: default
    scoring: Scoring = "half"
    draft_slot: int | None = Field(None, ge=1, le=max(rs.VALID_TEAMS))     # None: drawn from the seed
    waiver_mode: Literal["wednesday", "faab", "none"] = "wednesday"
    difficulty: Literal["normal", "hard"] = "normal"
    seed: int | None = Field(None, ge=0, le=MAX_SEED)
    starters: dict[str, int] | None = Field(None, max_length=len(replay_slots.SLOTS))   # slot -> count; None: standard
    scoring_rules: RulesBody | None = None              # None: the `scoring` preset as is
    start: Literal["full", "now"] = "full"              # "now": the live season, drafted today, from the next week
    bench: int = Field(6, ge=replay_slots.BENCH_RANGE[0], le=replay_slots.DYNASTY_BENCH_MAX)   # 10 unless dynasty
    live: bool = False                                  # the live season only: never play a simulated week
    mode: Literal["redraft", "dynasty", "keeper"] = "redraft"
    rookie_rounds: int = Field(4, ge=rs.ROOKIE_ROUNDS_RANGE[0], le=rs.ROOKIE_ROUNDS_RANGE[1])
    rookie_order: Literal["standings", "lottery"] = "standings"
    keepers: int = Field(3, ge=rs.KEEPERS_RANGE[0], le=rs.KEEPERS_RANGE[1])
    keeper_cost: Literal["free", "round"] = "free"
    ir_slots: int = Field(1, ge=rs.IR_SLOTS_RANGE[0], le=rs.IR_SLOTS_RANGE[1])
    taxi: int = Field(0, ge=rs.TAXI_RANGE[0], le=rs.TAXI_RANGE[1])   # taxi squad spots (dynasty leagues only)


def _lineup_and_scoring(body: CreateBody) -> tuple[dict[str, int], str, replay_scoring.ScoringRules | None]:
    """(starters, scoring, rules) from the body; ValueError (422) for a lineup or rules outside the bounds."""
    starters = dict(body.starters) if body.starters is not None else dict(rs.DEFAULT_STARTERS)
    problem = replay_slots.problem(starters)
    if problem:
        raise ValueError(problem)
    rules = replay_scoring.ScoringRules(**body.scoring_rules.model_dump()) if body.scoring_rules else None
    problem = rules and replay_scoring.problem(rules)
    if problem:
        raise ValueError(problem)
    return (starters, *replay_scoring.normalize(body.scoring, rules))


def _season(session: Session, wanted: int | str, seed: int, end_week: int) -> tuple[int, str, int]:
    """(season, kind, last real week) as sim_setup.kind_of; "random" picks a ready complete past season."""
    if wanted != "random":
        return (int(wanted), *sim_setup.kind_of(session, int(wanted)))
    ready = replay_pool.ready_last_weeks(session)
    if not ready:
        raise NoDataError("No season is ready to play yet: prepare one first.")
    fits = [season for season, last in ready.items() if last >= end_week]
    if not fits:
        raise ValueError(f"No prepared season has a week {end_week}: pick an earlier championship week.")
    return int(rs.rng(seed, "season").choice(fits)), sim_setup.REPLAY, 0


def _window(body: CreateBody, kind: str, through: int) -> dict:
    """Settings for when the league plays: a league starting now (the live season only) drafts today and plays
    from week through + 1, by default with a 4-team bracket, the deadline inside its shorter season."""
    now = body.start == "now"
    if now and kind != sim_setup.LIVE:
        raise ValueError("Only the season in progress can start now: other leagues start with a preseason draft.")
    if body.live and kind != sim_setup.LIVE:
        raise ValueError("Only the season in progress can be a live league.")
    playoff_teams = body.playoff_teams or (sim_setup.NOW_PLAYOFF_TEAMS if now else rs.default_playoff_teams(body.teams))
    window = {"playoff_teams": playoff_teams, "live_only": body.live, "sim_from": None if kind == sim_setup.REPLAY else through + 1,
              "regular_season_weeks": body.playoff_end_week - rs.playoff_rounds(playoff_teams)}
    if now:
        regular, deadline = sim_setup.now_window(through, body.playoff_end_week, playoff_teams)
        window.update(start_week=through + 1, regular_season_weeks=regular, trade_deadline_week=deadline)
    return window


@router.get("/games")
def games(session: Session = Depends(get_session)) -> dict:
    last = replay_live.last_weeks(session)
    return {"results": [league_views.listing(row, last.get(row.season, 0)) for row in rs.list_leagues(session)]}


@router.post("/games")
def create_game(body: CreateBody, session: Session = Depends(get_session)) -> dict:
    """A new league, drafted up to the user's first pick. Season "random": a seeded choice of a ready one. A live
    or future season is built from a server-side seed (_sim_seed) and frozen with the league, in the same
    transaction."""
    seed = body.seed if body.seed is not None else secrets.randbelow(MAX_SEED + 1)
    with errors():
        starters, scoring, rules = _lineup_and_scoring(body)        # 422 before any season lookup
        if body.bench > replay_slots.bench_max(body.mode):
            raise ValueError(f"A {body.mode} league has at most {replay_slots.bench_max(body.mode)} bench spots.")
        season, kind, through = _season(session, body.season, seed, body.playoff_end_week)
        slot = body.draft_slot or int(rs.rng(seed, "slot").integers(1, body.teams + 1))
        settings = Settings(season=season, teams=body.teams, scoring=scoring, draft_slot=slot,
                            waiver_mode=body.waiver_mode, difficulty=body.difficulty, starters=starters,
                            bench=body.bench, mode=body.mode, rookie_rounds=body.rookie_rounds,
                            rookie_order=body.rookie_order, keepers=body.keepers, keeper_cost=body.keeper_cost,
                            ir_slots=body.ir_slots, taxi=body.taxi, scoring_rules=rules,
                            adp_format=replay_adp_format.wanted(scoring, rules, starters),
                            **_window(body, kind, through))
        simulated = settings.sim_from is not None
        if settings.mode == "dynasty":
            with replay_data.exclusive() as free:   # busy: an import or stats load; the league goes on with what is in
                if free:
                    ensure_dynasty(session, season, kind)
        blob, raw = (_build(session, settings, _sim_seed()) if simulated else
                     (None, replay_pool.load_season_data(session, season, scoring, rules, settings.adp_format)))
        if settings.mode == "dynasty" and not raw.experience:
            # no draft picks and no rookie list on record: no rookie is known, so no taxi squad and no draft capital
            raise NoDataError(f"The {season} players' NFL experience is not loaded yet: try again in a minute, "
                              f"or prepare the {season} season again.")
        data = league_season(raw, settings)
        state = rg.create_game(settings, data, seed)
        name = (body.name or "").strip() or f"{season} {'Sim' if simulated else 'Replay'}"
        row = rs.create(session, name, settings, state, seed, commit=not simulated)
        if simulated:                               # never a league without its season
            replay_blob.store(session, row.id, kind, through, blob)
            session.commit()
            replay_blob.remember(session, row.id, raw)
        game = _game(row, settings, state, data)
        return {"game": views.summary(game), "events": views.new_events(game, None)}


def ensure_dynasty(session: Session, season: int, kind: str) -> None:
    """A dynasty league's lists, draft picks and birth dates (replay_dynasty_data.ensure) for the real season its
    data comes from: its own, or for a season simulated whole the one that season is built from. The caller holds
    replay_data.exclusive(). Nothing for a past season that is not prepared yet: a list stored before its players
    exist would be matched by name against too few of them, and a later prepare skips a stored list."""
    found = sim_setup.source(session) if kind == sim_setup.FUTURE else (season, None)
    if found is None:
        return
    if kind == sim_setup.REPLAY and not replay_pool.readiness(session, season)["ready"]:
        return      # not prepared: its prepare loads the lists after the players they are matched to (the route's 503)
    replay_dynasty_data.ensure(session, found[0], quick=True)


def _sim_seed() -> int:
    """The simulated future's own seed: server-side randomness, never the client's seed, so a league can't be
    recreated to scout a future already played (the season is frozen with the league, so it isn't needed again)."""
    return secrets.randbelow(MAX_SEED + 1)


def _build(session: Session, settings: Settings, seed: int,
           make: Callable[[Session, Settings, int], tuple[bytes, SeasonData]] | None = None) -> tuple[bytes, SeasonData]:
    """sim_setup.build (or `make`: a refresh's rebuild). NoDataError (the season isn't ready, or future_problem's
    reason) stays a 503; anything else is a fault in the simulation, never bad input: logged, and a 500 naming
    only the exception's type."""
    try:
        return (make or sim_setup.build)(session, settings, seed)
    except NoDataError:
        raise
    except Exception as exc:
        log.exception("Building the %s season failed", settings.season)
        raise HTTPException(500, f"The season could not be built ({type(exc).__name__}).") from exc


@router.get("/games/{game_id}")
def game_summary(game_id: GameId, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, views.summary)


@router.post("/games/{game_id}/delete")
def delete_game(game_id: GameId, session: Session = Depends(get_session)) -> dict:
    with errors(), game_lock(game_id):
        rs.delete(session, game_id)
        replay_blob.forget(session, game_id)
    return {"deleted": game_id}


# ---------------- a game's screens ----------------

@router.get("/games/{game_id}/draft")
def draft_board(game_id: GameId, position: str | None = None, search: str | None = Query(None, max_length=60),
                sort: Literal["rank", "adp", "projection"] = "rank",
                direction: Literal["asc", "desc"] | None = None,          # None: asc for rank/adp, desc for projection
                limit: int = Limit, offset: int = Offset, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, lambda game: views.draft(game, position, search, limit, offset, sort, direction))


@router.get("/games/{game_id}/team")
def team(game_id: GameId, team_id: int | None = TeamId, week: int | None = Week,
         session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, lambda game: views.team(game, team_id, week))


@router.get("/games/{game_id}/matchup")
def matchup(game_id: GameId, week: int | None = Week, team_id: int | None = TeamId,
            session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, lambda game: views.matchup(game, week, team_id))


@router.get("/games/{game_id}/scoreboard")
def scoreboard(game_id: GameId, week: int | None = Week, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, lambda game: views.scoreboard(game, week))


@router.get("/games/{game_id}/standings")
def standings(game_id: GameId, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, league_views.standings)


@router.get("/games/{game_id}/playoffs")
def playoffs(game_id: GameId, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, league_views.playoffs)


@router.get("/games/{game_id}/schedule")
def schedule(game_id: GameId, team_id: int | None = TeamId, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, lambda game: league_views.schedule(game, team_id))


@router.get("/games/{game_id}/activity")
def activity(game_id: GameId, kind: str | None = Query(None, max_length=80), limit: int = Limit,
             offset: int = Offset, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, lambda game: league_views.activity(game, kind, limit, offset))


@router.get("/games/{game_id}/chat")
def chat(game_id: GameId, limit: int = Limit, offset: int = Offset, session: Session = Depends(get_session)) -> dict:
    """The league chat, newest first: the CPUs talk, the user reads."""
    return show(session, game_id, lambda game: league_views.chat(game, limit, offset))


@router.get("/games/{game_id}/players")
def players(game_id: GameId, position: str | None = None, search: str | None = Query(None, max_length=60),
            status: str | None = None, sort: str = "value", limit: int = Limit, offset: int = Offset,
            direction: str | None = Query(None, alias="dir"), stats: str | None = None,
            stat_week: int | None = Query(None, ge=1, le=22),
            session: Session = Depends(get_session)) -> dict:
    """The waiver wire: the whole pool, filtered, sorted and paged, with the chosen stat columns."""
    return show(session, game_id, lambda game: league_views.players(game, position, search, status, sort, limit,
                                                                    offset, direction, stats, stat_week))


@router.get("/games/{game_id}/players/{player_id}")
def player(game_id: GameId, player_id: DbId, session: Session = Depends(get_session)) -> dict:
    def card(game: views.Game) -> dict:
        shown = league_views.player(game, player_id)
        return {**shown, "espn_id": _espn_id(session, player_id, shown["player"]["player"]["name"])}
    return show(session, game_id, card)


def _espn_id(session: Session, player_id: int, name: str) -> str | None:
    """His ESPN id, for the card's link to his ESPN page (past seasons' stats); None for a simulated player, who
    has no row here or whose id is another man's, and for an id that is not a plain number."""
    row = session.get(Player, player_id)
    found = (row.espn_player_id or "") if row is not None and row.full_name == name else ""
    return found if found.isascii() and found.isdigit() else None


@router.get("/games/{game_id}/box")
def box_score(game_id: GameId, week: int = Query(ge=1, le=22), team: str = Query(min_length=2, max_length=3),
              session: Session = Depends(get_session)) -> dict:
    """A played NFL game's box score, both teams (`team` is either side)."""
    return show(session, game_id, lambda game: league_views.box_score(game, week, team))


@router.get("/games/{game_id}/claims")
def claims(game_id: GameId, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, league_views.claims)


@router.get("/games/{game_id}/trades")
def trades(game_id: GameId, session: Session = Depends(get_session)) -> dict:
    return show(session, game_id, league_views.trades)
