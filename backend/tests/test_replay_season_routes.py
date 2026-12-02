"""A dynasty or keeper league's seasons over HTTP (api/replay_season_routes.py): next-season on a replay season and on
the live one (the stand-in simulator of test_replay_sim_leagues), keepers, history, and the refusals.

A complete season is written into the league's row from the engine (a six-team, three-week season), so a test does not
play a whole season through the API. The tables hold each season's rookie-draft list (replay_fakes.seed_db), which is
where a loaded season's rookie class comes from."""
from collections.abc import Iterator
from dataclasses import replace
from types import MappingProxyType

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from api import replay_season_routes
from config import get_settings
from database.db import get_session
from database.models import Base, ReplayLeague, ReplaySeasonData
from services import replay_blob, replay_data, replay_dynasty_data, replay_game as rg, replay_pool, replay_state as rs
from services.valuation import NoDataError
from tests import replay_fakes as fakes
from tests.test_replay_offseason import play_season, small
from tests.test_replay_routes import get, post, refused

FIRST = fakes.fake_season()
SECOND = fakes.next_season(FIRST)
SEED = 3


def _app(seasons, url: str, prepare=None) -> Iterator[tuple[TestClient, Engine]]:
    engine = create_engine(url, connect_args={"check_same_thread": False},
                           **({"poolclass": StaticPool} if url == "sqlite://" else {}))
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for n, data in enumerate(seasons):
            fakes.seed_db(session, data, scores=data.season != 2026, players=n == 0)
        if prepare:
            prepare(session)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override() -> Iterator[Session]:
        with factory() as session:
            yield session

    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("API_TOKEN", raising=False)
        get_settings.cache_clear()
        from main import create_app

        app = create_app(warm_cache=False)
    app.dependency_overrides[get_session] = override
    with TestClient(app, base_url="http://localhost") as client:
        yield client, engine
    engine.dispose()


@pytest.fixture(scope="module")
def app() -> Iterator[tuple[TestClient, Engine]]:
    replay_pool.clear_cache()
    yield from _app((FIRST, SECOND), "sqlite://")
    replay_pool.clear_cache()


def finished(client: TestClient, engine: Engine, settings: rs.Settings, data) -> int:
    """A league whose first season (`settings`, played by the engine on `data` as the database loads it) is over."""
    game = post(client, "/games", {"season": settings.season, "seed": SEED, "teams": settings.teams,
                                   "mode": settings.mode})["game"]
    state = play_season(rg.create_game(settings, data, SEED), settings, data, SEED)
    with Session(engine) as session:
        rs.save(session, session.get(ReplayLeague, game["id"]), state, settings)
    return game["id"]


def _loaded(engine: Engine, season: int):
    with Session(engine) as session:
        return replay_pool.load_season_data(session, season, "half")


def test_a_dynasty_league_moves_on_to_the_next_replay_season(app):
    client, engine = app
    settings = small()
    game_id = finished(client, engine, settings, _loaded(engine, FIRST.season))

    shown = get(client, f"/games/{game_id}")
    assert shown["next_season"] == {"season": SECOND.season, "available": True, "reason": None}
    assert shown["next_action"]["step"] == "next_season" and shown["seasons_played"] == 1

    answer = post(client, f"/games/{game_id}/next-season")

    summary = answer["game"]
    assert summary["season"] == SECOND.season and summary["phase"] == "draft" and summary["draft"]["kind"] == "rookie"
    assert summary["kind"] == "replay" and summary["seasons_played"] == 1 and summary["next_season"] is None
    with Session(engine) as session:
        row = session.get(ReplayLeague, game_id)
        assert row.season == SECOND.season and rs.settings_from_json(row.settings).season == SECOND.season
        assert session.get(ReplaySeasonData, game_id) is None
    history = get(client, f"/games/{game_id}/history")["results"]
    assert [line["season"] for line in history] == [FIRST.season]
    assert refused(client, f"/games/{game_id}/next-season")[0] == 422


def test_a_dynasty_offseason_over_http_is_a_rookie_draft_then_a_cut_down(app):
    client, engine = app
    settings = small()
    game_id = finished(client, engine, settings, _loaded(engine, FIRST.season))
    game = f"/games/{game_id}"

    drafting = post(client, game + "/next-season")["game"]
    board = get(client, game + "/draft", limit=200)["results"]
    cutting = post(client, game + "/draft/auto", whole_draft=True)["game"]
    mine = get(client, game + "/team", week=cutting["week"])
    over = len(mine["results"]) - settings.roster_size
    listed = next(row["mode"] for row in get(client, "/games")["results"] if row["id"] == game_id)
    for row in mine["results"][-over:]:                          # the screen's Drop buttons, with the week it shows
        answer = post(client, game + "/drop", {"player_id": row["player"]["id"], "week": mine["week"]})

    assert drafting["phase"] == "draft" and drafting["week"] == 0 and drafting["matchup"] is None
    assert drafting["draft"] == {"kind": "rookie", "rounds": settings.rookie_rounds, "linear": True}
    assert board and all(fakes.is_rookie(row["player"]["id"], SECOND.season) for row in board)
    assert (cutting["phase"], cutting["next_action"]) == ("cutdown", {"step": "cut", "label": f"Cut {over} players"})
    assert cutting["matchup"] is None and mine["week"] == cutting["week"] == 0 and over == settings.rookie_rounds
    assert listed == "dynasty"
    assert (answer["game"]["phase"], answer["game"]["week"], answer["game"]["draft"]) == ("open", 1, None)
    assert answer["game"]["seasons_played"] == 1 and answer["game"]["matchup"] is not None


def test_a_dynasty_league_loads_its_data_when_created_and_rolled_over_and_a_keeper_league_does_not(app, monkeypatch):
    client, engine = app
    asked: list[tuple[int, bool]] = []
    monkeypatch.setattr(replay_dynasty_data, "ensure",
                        lambda session, season, quick=False: asked.append((season, quick)) or {})
    keeper = finished(client, engine, small(mode="keeper"), _loaded(engine, FIRST.season))
    post(client, f"/games/{keeper}/next-season")
    dynasty = finished(client, engine, small(), _loaded(engine, FIRST.season))
    post(client, f"/games/{dynasty}/next-season")
    with replay_data.exclusive():                       # an import is running: the league starts with what is loaded
        busy = post(client, "/games", {"season": FIRST.season, "seed": SEED, "teams": 6, "mode": "dynasty"})["game"]

    # inside a request: one short try per list (quick)
    assert asked == [(FIRST.season, True), (SECOND.season, True)] and busy["settings"]["mode"] == "dynasty"


def test_a_season_that_is_not_prepared_downloads_no_lists(app, monkeypatch):
    """Its prepare stores the lists after the players they are matched to; a list stored first would stay short."""
    client, _ = app
    asked: list[int] = []
    monkeypatch.setattr(replay_dynasty_data, "ensure", lambda session, season, quick=False: asked.append(season) or {})
    real = replay_pool.readiness
    monkeypatch.setattr(replay_pool, "readiness", lambda session, season, *args: {**real(session, season, *args), "ready": False})

    status, _ = refused(client, "/games", {"season": FIRST.season, "seed": SEED, "teams": 6, "mode": "dynasty"})

    assert (status, asked) == (503, [])                 # refused as before, and nothing was fetched on the way


def test_a_dynasty_league_is_not_created_when_no_players_experience_is_known(app, monkeypatch):
    """No draft picks and no rookie list on record: nobody could go on the taxi squad and no rookie has a price."""
    client, _ = app
    real = replay_pool.load_season_data
    monkeypatch.setattr(replay_pool, "load_season_data",
                        lambda *args, **kwargs: replace(real(*args, **kwargs), experience=MappingProxyType({})))
    body = {"season": FIRST.season, "seed": SEED, "teams": 6, "mode": "dynasty"}

    status, detail = refused(client, "/games", body)

    assert (status, detail) == (503, f"The {FIRST.season} players' NFL experience is not loaded yet: try again in a "
                                     f"minute, or prepare the {FIRST.season} season again.")
    assert post(client, "/games", {**body, "mode": "keeper"})["game"]["settings"]["mode"] == "keeper"


def test_a_dynasty_league_is_not_rolled_over_without_its_rookie_class(app, monkeypatch):
    """No rookie list and no draft picks on record: the rookie draft would have no picks and pass unseen."""
    client, engine = app
    game_id = finished(client, engine, small(), _loaded(engine, FIRST.season))
    real = replay_pool.load_season_data

    def no_rookies(session, season, *args, **kwargs):
        data = real(session, season, *args, **kwargs)
        return replace(data, experience=MappingProxyType({})) if season == SECOND.season else data

    monkeypatch.setattr(replay_pool, "load_season_data", no_rookies)
    status, detail = refused(client, f"/games/{game_id}/next-season")

    assert (status, detail) == (503, f"The {SECOND.season} rookie class is not loaded: prepare the {SECOND.season} season again.")
    assert get(client, f"/games/{game_id}")["phase"] == "complete"          # nothing moved


def test_the_frozen_season_row_is_added_replaced_and_deleted(app):
    """Every way a rollover leaves the league's one frozen season: onto a simulated season, onto another, onto a
    plain replay (and a replay onto a replay: nothing to delete)."""
    client, engine = app
    game_id = finished(client, engine, small(), _loaded(engine, FIRST.season))
    seen = []
    with Session(engine) as session:
        for kind, through, blob in (("live", 5, b"one"), ("future", 0, b"two"), ("replay", 0, None), ("replay", 0, None)):
            replay_season_routes._store(session, game_id, kind, through, blob)
            session.commit()
            session.expire_all()
            row = session.get(ReplaySeasonData, game_id)
            seen.append(None if row is None else (row.kind, row.known_through, row.blob))

    assert seen == [("live", 5, b"one"), ("future", 0, b"two"), None, None]


def test_a_keeper_league_chooses_keepers_then_drafts(app):
    client, engine = app
    settings = small(mode="keeper", keeper_cost="round")
    game_id = finished(client, engine, settings, _loaded(engine, FIRST.season))

    summary = post(client, f"/games/{game_id}/next-season")["game"]
    assert summary["phase"] == "keepers" and summary["next_action"]["step"] == "keepers"
    page = get(client, f"/games/{game_id}/keepers")
    assert page["limit"] == settings.keepers and page["cost"] == "round" and page["results"]
    best = [row["player"]["id"] for row in page["results"][:2]]

    answer = post(client, f"/games/{game_id}/keepers", {"player_ids": best})

    assert answer["game"]["phase"] == "draft" and answer["game"]["draft"]["kind"] == "keeper"
    assert any("kept" in event["text"] for event in answer["events"])
    assert refused(client, f"/games/{game_id}/keepers")[0] == 422          # no longer choosing
    drafted = post(client, f"/games/{game_id}/draft/auto", whole_draft=True)["game"]
    assert drafted["phase"] == "open" and drafted["week"] == 1


def test_the_refusals(app, monkeypatch):
    client, engine = app
    redraft = finished(client, engine, small(mode="redraft"), _loaded(engine, FIRST.season))
    status, detail = refused(client, f"/games/{redraft}/next-season")
    assert status == 422 and "redraft" in detail

    dynasty = finished(client, engine, small(), _loaded(engine, FIRST.season))
    # scoped patches: monkeypatch.undo() would also undo conftest's (no downloads, no developer caches)
    with monkeypatch.context() as patch:
        patch.setattr(replay_season_routes.sim_setup, "kind_of", lambda session, season: (_ for _ in ()).throw(
            ValueError("no such season")))
        status, detail = refused(client, f"/games/{dynasty}/next-season")
    assert (status, detail) == (422, f"The {SECOND.season} season has not been played or simulated yet.")

    real = replay_pool.load_season_data

    def unprepared(session, season, *args, **kwargs):
        if season == SECOND.season:
            raise NoDataError("not loaded")
        return real(session, season, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(replay_season_routes.replay_pool, "load_season_data", unprepared)
        status, detail = refused(client, f"/games/{dynasty}/next-season")
    assert status == 503 and str(SECOND.season) in detail
    assert get(client, f"/games/{dynasty}")["season"] == FIRST.season                # nothing was saved


# ---------------- picks and the taxi squad across a rollover ----------------

def _taken(client: TestClient, game: str, deals: list[dict]) -> dict:
    """Propose the first deal the CPU would take (asked with /trades/evaluate first, as the screen does)."""
    for deal in deals:
        if post(client, game + "/trades/evaluate", deal)["verdict"]["accepted"]:
            answer = post(client, game + "/trades/propose", deal)
            assert answer["executed"], answer
            return deal
    raise AssertionError("no CPU took any of the deals")


def _play_out(client: TestClient, game: str) -> dict:
    """Every week through the season's end, by the scorebug's button."""
    summary = get(client, game)
    while summary["phase"] != "complete":
        step = summary["next_action"]["step"]
        summary = post(client, game + "/advance", {"step": step, "week": summary["week"]})["game"]
    return summary


def test_a_dynasty_league_trades_picks_in_season_and_in_its_rookie_draft_then_stashes_a_rookie(app):
    client, engine = app
    settings = small(taxi=2)
    data = _loaded(engine, FIRST.season)
    game_id = post(client, "/games", {"season": settings.season, "seed": SEED, "teams": settings.teams,
                                      "mode": "dynasty", "taxi": 2})["game"]["id"]
    game = f"/games/{game_id}"
    state = rg.auto_draft(rg.create_game(settings, data, SEED), settings, data, SEED)
    with Session(engine) as session:
        rs.save(session, session.get(ReplayLeague, game_id), state, settings)
    user = rs.user_team(state)
    cpu_firsts = [p for p in get(client, game + "/trades")["picks"]
                  if p["season"] == SECOND.season and p["round"] == 1 and not p["owner"]["is_user"]]

    # in season: the user's player for a CPU's first-round pick of next year's rookie draft
    bought = _taken(client, game, [{"to_team": p["owner"]["team_id"], "give": [pid], "get": [p["id"]], "week": 1}
                                   for pid in user.roster for p in cpu_firsts])
    assert get(client, game)["seasons_played"] == 0
    _play_out(client, game)
    drafting = post(client, game + "/next-season")["game"]
    board = get(client, game + "/draft")
    held = [slot for slot in board["slots"] if slot["team"]["is_user"] and not slot["original_team"]["is_user"]]

    assert drafting["phase"] == "draft" and drafting["draft"]["kind"] == "rookie" and drafting["trades_open"]
    assert [(slot["round"], slot["original_team"]["team_id"]) for slot in held] == [
        (1, bought["to_team"])]

    # in the rookie draft: a pick still on the board and a future pick, from one CPU
    trades = get(client, game + "/trades")
    assert trades["open"]
    roster = get(client, game + "/team", week=0)["results"]
    on_board = [p for p in trades["picks"] if p["season"] == SECOND.season and not p["owner"]["is_user"]]
    later = {p["owner"]["team_id"]: p for p in trades["picks"]
             if p["season"] == SECOND.season + 1 and not p["owner"]["is_user"]}
    assert all(p["label"].startswith(f"{SECOND.season} pick ") for p in on_board)
    deals = [{"to_team": p["owner"]["team_id"], "give": [row["player"]["id"]],
              "get": [p["id"], later[p["owner"]["team_id"]]["id"]], "week": 0}
             for row in roster for p in on_board if p["owner"]["team_id"] in later]
    got = _taken(client, game, deals)
    after = get(client, game + "/trades")
    mine = {p["id"] for p in after["picks"] if p["owner"]["is_user"]}
    assert set(got["get"]) <= mine                         # the CPUs never make a pick of the user's

    # the draft ends, a rookie goes to the taxi squad in the cut-down, the season starts
    cutting = post(client, game + "/draft/auto", whole_draft=True)["game"]
    assert cutting["phase"] == "cutdown" and not cutting["trades_open"]
    team = get(client, game + "/team", week=0)
    rookie = next(pid for pid in team["taxi_eligible"] if fakes.is_rookie(pid, SECOND.season))
    summary = post(client, game + "/taxi/place", {"player_id": rookie, "week": 0})["game"]
    while summary["phase"] == "cutdown":
        last = get(client, game + "/team", week=0)["results"][-1]["player"]["id"]
        summary = post(client, game + "/drop", {"player_id": last, "week": 0})["game"]

    assert (summary["phase"], summary["week"]) == ("open", 1)
    assert rookie in [row["player"]["id"] for row in get(client, game + "/team", week=1)["taxi"]]
    assert not [p for p in get(client, game + "/trades")["picks"] if p["season"] == SECOND.season]


# ---------------- onto the live season ----------------

# the stand-in simulator and its calendar (fixtures, used by name)
from tests.test_replay_sim_leagues import FULL, LIVE, THROUGH, play_through  # noqa: E402
from tests.test_replay_sim_leagues import engine_stand_in, live_today  # noqa: E402, F401

BEFORE = fakes.fake_season(LIVE - 1)


@pytest.fixture
def live_app(engine_stand_in, live_today) -> Iterator[tuple[TestClient, Engine]]:
    replay_pool.clear_cache()
    replay_blob.clear_cache()
    yield from _app((BEFORE, FULL), "sqlite://",
                    lambda session: play_through(session, THROUGH))
    replay_pool.clear_cache()
    replay_blob.clear_cache()


def test_a_dynasty_league_moves_on_to_the_live_season_and_freezes_it(live_app):
    client, engine = live_app
    settings = small(season=LIVE - 1)
    game_id = finished(client, engine, settings, _loaded(engine, LIVE - 1))

    summary = post(client, f"/games/{game_id}/next-season")["game"]

    assert (summary["season"], summary["kind"], summary["sim_from"]) == (LIVE, "live", THROUGH + 1)
    with Session(engine) as session:
        row = session.get(ReplaySeasonData, game_id)
        assert (row.kind, row.known_through) == ("live", THROUGH)
        frozen = replay_blob.load(session, game_id)
        settings_now = rs.settings_from_json(session.get(ReplayLeague, game_id).settings)
    assert settings_now.sim_from == THROUGH + 1 and settings_now.start_week == 1 and frozen.season == LIVE
    assert replace(settings_now, season=settings.season, sim_from=None) == settings
