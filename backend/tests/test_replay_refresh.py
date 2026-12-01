"""Refreshing a live Replay league on the newest real weeks (services/replay_refresh.py, POST .../refresh) and the
live_only switch. The engine is the stand-in of test_replay_sim_leagues (fake_simulate: the real season's weeks,
shifted by the seed), on its live season real through THROUGH."""
import json
from contextlib import contextmanager
from dataclasses import replace
from types import MappingProxyType

import pytest
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.testclient import TestClient

from api import replay_routes
from database import populate_stats
from database.models import Base, ReplayInjury
from database.models import NflGame, ReplayLeague, ReplayProjection, ReplaySeasonData
from services import replay_blob, replay_data, replay_refresh, replay_state as rs, sim_setup, system_status
from services.replay_pool import PoolPlayer
from tests import replay_fakes as fakes
from tests.test_replay_routes import _snapshot, get, post, refused
from tests.test_replay_sim_leagues import (  # noqa: F401 (fixtures)
    FULL, LIVE, THROUGH, _correct_stats, _frozen, app, client, engine_stand_in, live_today, play_through,
)

FIRST_SIM = THROUGH + 1


@pytest.fixture(autouse=True)
def real_through_again(app):
    """Each test starts with the live season real through THROUGH and no prepare recorded."""
    yield
    _, engine = app
    with Session(engine) as session:
        session.execute(update(NflGame).where(NflGame.season == LIVE, NflGame.week > THROUGH)
                        .values(home_score=None, away_score=None))
        session.commit()
        system_status.record(session, replay_data.LIVE_KEY, {})


def _league(client, draft: bool = True, **body) -> str:
    game = "/games/%d" % post(client, "/games", {"season": LIVE, "seed": 4, "draft_slot": 3, **body})["game"]["id"]
    if draft:
        post(client, game + "/draft/auto", whole_draft="true")
    return game


def _id(game: str) -> int:
    return int(game.rsplit("/", 1)[1])


def _real_through(engine, week: int) -> None:
    with Session(engine) as session:
        play_through(session, week)


def _row(engine, game: str) -> tuple[ReplayLeague, ReplaySeasonData]:
    with Session(engine) as session:
        return session.get(ReplayLeague, _id(game)), session.get(ReplaySeasonData, _id(game))


def _open_at(client, game: str, week: int) -> dict:
    """Played up to `week`, its lineups open."""
    while (summary := get(client, game))["week"] < week or summary["phase"] != "open":
        step = "wednesday" if summary["phase"] == "waivers" else "play"
        post(client, game + "/advance", {"step": step, "week": summary["week"]})
    return summary


def _refresh(client, game: str, download: bool = False) -> dict:
    return post(client, game + "/refresh", {"download": download})


def _weeks(table, weeks) -> dict:
    return {key: value for key, value in table.items() if key[1] in weeks}


@contextmanager
def _without(engine, model, where):
    """The module's shared database without those rows, put back afterwards."""
    table = model.__table__
    with Session(engine) as session:
        rows = [dict(row) for row in session.execute(select(table).where(where)).mappings()]
        session.execute(delete(table).where(where))
        session.commit()
    try:
        yield
    finally:
        with Session(engine) as session:
            session.execute(insert(table), rows)
            session.commit()


# ---------------- a refresh ----------------

def test_a_refresh_takes_the_new_real_weeks_and_keeps_the_past(app, monkeypatch):
    client, engine = app
    monkeypatch.setattr(replay_routes, "_sim_seed", lambda: 1)   # the stand-in shifts points by seed % 3: never 0 here
    game = _league(client)
    old = _frozen(engine, game)
    league, _ = _row(engine, game)
    _real_through(engine, THROUGH + 2)

    answer = _refresh(client, game)

    new = _frozen(engine, game)
    after, season_row = _row(engine, game)
    with Session(engine) as session:
        rows = session.scalar(select(func.count()).select_from(ReplaySeasonData)
                              .where(ReplaySeasonData.league_id == _id(game)))
    assert answer["refreshed"] == {"from_week": FIRST_SIM, "through": THROUGH + 2}
    assert (answer["download"], answer["message"], answer["events"]) == (None, None, [])
    assert (answer["game"]["sim_from"], answer["game"]["kind"]) == (THROUGH + 3, "live")
    assert answer["game"]["refresh"] == {"allowed": True, "reason": None}
    new_weeks = (FIRST_SIM, FIRST_SIM + 1)
    assert _weeks(new.actual, new_weeks) == _weeks(FULL.actual, new_weeks)          # real now
    assert _weeks(old.actual, new_weeks) != _weeks(FULL.actual, new_weeks)          # simulated before
    past = range(1, FIRST_SIM)
    for name in ("actual", "box", "scores"):
        assert _weeks(getattr(new, name), past) == _weeks(getattr(old, name), past), name
    assert after.state == league.state and rs.settings_from_json(after.settings).sim_from == THROUGH + 3
    assert rows == 1 and season_row.known_through == THROUGH + 2 and new is not old


def test_a_stat_correction_never_rewrites_a_week_the_league_knew(app):
    client, engine = app
    game = _league(client)
    old = _frozen(engine, game)
    star = next(pid for (pid, week) in FULL.actual if week == 1 and pid // 1000 == 11)
    _real_through(engine, FIRST_SIM)
    with Session(engine) as session:
        _correct_stats(session, star, 100)

    try:
        _refresh(client, game)
    finally:
        with Session(engine) as session:                         # the module's database is shared: undo it
            _correct_stats(session, star, -100)

    assert _frozen(engine, game).actual[(star, 1)] == old.actual[(star, 1)]


@pytest.mark.parametrize("kind", ["draft", "played", "replay", "future"])
def test_a_refresh_is_refused_with_the_reason(app, kind):
    client, engine = app
    game = _league(client, draft=kind != "draft")
    if kind == "played":
        _open_at(client, game, FIRST_SIM)
        post(client, game + "/advance", {"step": "play", "week": FIRST_SIM})
    if kind in ("replay", "future"):
        with Session(engine) as session:
            row = session.get(ReplayLeague, _id(game))
            row.settings = rs.to_json(replace(rs.settings_from_json(row.settings),
                                              sim_from=None if kind == "replay" else 1))
            session.commit()
    _real_through(engine, THROUGH + 2)

    status, detail = refused(client, game + "/refresh", {"download": False})

    expected = {"draft": "Finish the draft first.",
                "played": f"This league has played week {FIRST_SIM}, its first simulated week: its history no longer "
                          "matches the real season.",
                "replay": replay_refresh.NOT_LIVE, "future": replay_refresh.NOT_LIVE}[kind]
    assert (status, detail) == (422, expected)
    summary = get(client, game)["refresh"]
    assert summary == {"allowed": False, "reason": None if kind in ("replay", "future") else expected}


def test_an_unknown_league_is_a_404(client):
    assert refused(client, "/games/99999/refresh", {"download": False})[0] == 404


def test_nothing_new_without_a_download_changes_nothing(app):
    client, engine = app
    game = _league(client)
    league, season = _row(engine, game)

    answer = _refresh(client, game)

    after, stored = _row(engine, game)
    assert answer["message"] == f"Week {FIRST_SIM}'s NFL games are not final yet."
    assert (answer["refreshed"], answer["download"], answer["game"]["sim_from"]) == (None, None, FIRST_SIM)
    assert stored.blob == season.blob and after.settings == league.settings and after.state == league.state


def test_nothing_new_with_a_download_starts_it(app, monkeypatch):
    client, _ = app
    game = _league(client)
    started = []
    status = {"season": LIVE, "status": "running", "step": "starting", "error": None}
    monkeypatch.setattr(replay_data, "start_prepare", lambda season, **kw: started.append((season, kw)) or status)

    answer = _refresh(client, game, download=True)

    assert answer["download"] == status and answer["refreshed"] is None and answer["message"] is None
    assert answer["started"] is True
    assert started[0][0] == LIVE and started[0][1]["results"] is True


def test_a_week_counts_only_once_its_projections_are_loaded(app):
    client, engine = app
    game = _league(client)
    _real_through(engine, THROUGH + 2)

    with _without(engine, ReplayProjection, ReplayProjection.week >= THROUGH + 2):
        answer = _refresh(client, game)
        waiting = _refresh(client, game)

    assert answer["refreshed"] == {"from_week": FIRST_SIM, "through": THROUGH + 1}
    assert waiting["refreshed"] is None and waiting["message"] == (
        f"Week {THROUGH + 2}'s games are final, but its projections or injury reports are not loaded yet. Try again.")


@pytest.mark.parametrize("busy", ["import", "stats load"])
def test_nothing_is_rebuilt_while_an_import_or_a_stats_load_runs(app, busy):
    client, engine = app
    game = _league(client)
    _, season = _row(engine, game)
    _real_through(engine, THROUGH + 2)

    with replay_data._prepare_lock if busy == "import" else populate_stats.LOAD_LOCK:
        answer = _refresh(client, game, download=True)       # nothing is started either: it is not this league's
        held = _row(engine, game)[1].blob
    after = _refresh(client, game)

    assert (answer["refreshed"], answer["started"], answer["game"]["sim_from"]) == (None, False, FIRST_SIM)
    assert answer["download"]["status"] == "running" and held == season.blob
    assert after["refreshed"] == {"from_week": FIRST_SIM, "through": THROUGH + 2}


def test_the_injury_tags_loaded_limit_the_weeks_too(app):
    _, engine = app
    _real_through(engine, THROUGH + 2)

    with _without(engine, ReplayInjury, ReplayInjury.week > THROUGH + 1), Session(engine) as session:
        usable = replay_refresh.usable_through(session, LIVE)

    assert usable == THROUGH + 1


def test_a_gap_in_the_projected_weeks_stops_there(app):
    _, engine = app
    _real_through(engine, THROUGH + 2)

    with _without(engine, ReplayProjection, ReplayProjection.week == THROUGH + 1), Session(engine) as session:
        usable = replay_refresh.usable_through(session, LIVE)

    assert usable == THROUGH


def test_no_week_is_usable_from_empty_tables():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        assert replay_refresh.usable_through(session, LIVE) == 0


def test_a_save_that_fails_leaves_the_league_as_it_was(app, monkeypatch):
    client, engine = app
    game = _league(client)
    league, season = _row(engine, game)
    old = _frozen(engine, game)
    _real_through(engine, THROUGH + 2)
    quiet = TestClient(client.app, base_url="http://localhost", raise_server_exceptions=False)

    def fail(*args, **kwargs):                                   # after the new season was flushed
        raise OperationalError("UPDATE", {}, Exception("disk I/O error"))

    with monkeypatch.context() as patch:
        patch.setattr(rs, "save", fail)
        response = quiet.post(f"/api/replay{game}/refresh", json={"download": False})

    after, stored = _row(engine, game)
    assert response.status_code == 500
    assert stored.blob == season.blob and stored.known_through == season.known_through
    assert after.settings == league.settings and _frozen(engine, game) is old
    assert not replay_data._prepare_lock.locked() and not populate_stats.LOAD_LOCK.locked()
    assert get(client, game)["sim_from"] == FIRST_SIM


def test_a_player_seen_only_through_his_old_simulated_projection_stays_visible():
    """A real backup with no ADP whose one record was the simulated week the league was in: a CPU may hold him."""
    backup = PoolPlayer(990002, "Backup Guy", "QB")
    pool = MappingProxyType({**FULL.players, backup.player_id: backup})
    old = replace(FULL, players=pool,
                  projected=MappingProxyType({**FULL.projected, (backup.player_id, FIRST_SIM): 9.0}))
    new = replace(FULL, players=pool,
                  projected=MappingProxyType({**FULL.projected, (backup.player_id, FIRST_SIM + 2): 9.0}))
    assert backup.player_id in old.as_of(FIRST_SIM).players and backup.player_id not in new.as_of(FIRST_SIM).players

    kept = replay_refresh.carry_over(old, new, FIRST_SIM)

    assert backup.player_id in kept.as_of(FIRST_SIM).players


def test_a_refresh_keeps_the_dynasty_board_the_league_drafted_on():
    listed = MappingProxyType({next(iter(FULL.players)): 3.0})
    new = replace(FULL, dynasty_adp=listed, rookie_adp=listed, experience=MappingProxyType({1: 0}))   # imported since

    kept = replay_refresh.carry_over(FULL, new, FIRST_SIM)

    assert (kept.dynasty_adp, kept.rookie_adp, kept.experience) == (FULL.dynasty_adp, FULL.rookie_adp, FULL.experience)


def test_a_carried_player_keeps_the_teams_of_his_past_games():
    gone = next(pid for pid, games in FULL.team_by_week.items() if games and games[0][0] < FIRST_SIM)
    new = replace(FULL, players=MappingProxyType({pid: p for pid, p in FULL.players.items() if pid != gone}),
                  team_by_week=MappingProxyType({pid: g for pid, g in FULL.team_by_week.items() if pid != gone}))

    kept = replay_refresh.carry_over(FULL, new, FIRST_SIM)

    assert kept.team_by_week[gone] == tuple(g for g in FULL.team_by_week[gone] if g[0] < FIRST_SIM)


def test_the_saved_games_list_agrees_with_the_summary_once_every_week_is_real(app):
    client, engine = app
    game = _league(client)
    _real_through(engine, FULL.last_week)

    before = next(row["kind"] for row in get(client, "/games")["results"] if row["id"] == _id(game))
    _refresh(client, game)
    after = next(row["kind"] for row in get(client, "/games")["results"] if row["id"] == _id(game))

    assert (before, after) == ("live", "replay")


# ---------------- the background download ----------------

def _download(app, monkeypatch, load) -> list:
    _, engine = app
    steps: list = []

    def prepare(session, season, force=False, on_step=None):
        steps.append(("prepare", replay_data.status(session)["step"]))
        return {"errors": {}}

    monkeypatch.setattr(replay_data, "load_results", load(engine, steps))
    monkeypatch.setattr(replay_data, "prepare_season", prepare)
    replay_data._prepare_lock.acquire()
    replay_data._run_prepare(engine, LIVE, False, True)
    with Session(engine) as session:
        steps.append(replay_data.status(session))
    return steps


def test_the_download_loads_the_results_first(app, monkeypatch):
    def load(engine, steps):
        def results(seasons):
            with Session(engine) as session:
                steps.append((seasons, replay_data.status(session)["step"]))
        return results

    steps = _download(app, monkeypatch, load)

    assert steps[:2] == [([LIVE], "results"), ("prepare", "results")]
    assert (steps[2]["status"], steps[2]["error"]) == ("done", None) and not replay_data._prepare_lock.locked()


def test_a_failed_download_names_the_exception_type_only(app, monkeypatch):
    def load(engine, steps):
        def results(seasons):
            raise RuntimeError("https://example.test/?apiKey=secret")
        return results

    steps = _download(app, monkeypatch, load)

    assert (steps[-1]["status"], steps[-1]["error"]) == ("failed", "RuntimeError") and len(steps) == 1
    assert steps[-1]["step"] == "results"                        # which step failed


def test_a_results_download_that_fetched_nothing_is_reported(app, monkeypatch):
    def load(engine, steps):
        return lambda seasons: (f"player_stats {LIVE}",)        # populate_stats kept the old rows

    steps = _download(app, monkeypatch, load)

    assert (steps[-1]["status"], steps[-1]["error"]) == ("done", f"downloads failed: player_stats {LIVE}")


def test_the_stats_load_names_the_downloads_that_failed_and_forgets_them_next_time(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    feed = populate_stats.Feed("player_stats", populate_stats.PlayerStatsWeekly, lambda seasons: 1 / 0, "", "", "", "")
    monkeypatch.setattr(populate_stats, "engine", engine)
    monkeypatch.setattr(populate_stats, "FEEDS", [feed])
    for step in ("ensure_schema", "apply_latest_teams", "sync_crosswalk", "load_snap_counts", "load_schedules", "load_injury_reports",
                 "load_depth_charts", "load_expert_rankings", "load_advanced_stats", "record_load",
                 "learn_source_weights"):
        monkeypatch.setattr(populate_stats, step, lambda *args: None)

    failed = populate_stats.load_data([LIVE])
    monkeypatch.setattr(populate_stats, "FEEDS", [])
    clean = populate_stats.load_data([LIVE])

    assert (failed, clean) == ((f"player_stats {LIVE}",), ()) and not populate_stats.LOAD_LOCK.locked()


def test_a_prepare_asked_for_during_a_rebuild_is_told_to_wait_not_that_it_is_done(app):
    _, engine = app
    with Session(engine) as session:
        system_status.record(session, replay_data.STATUS_KEY, {"season": 2019, "status": "done", "step": None, "error": None})

    with replay_data.exclusive() as free:                       # a refresh's rebuild holds the import lock
        answer = replay_data.start_prepare(LIVE, bind=engine)
        polled = get(app[0], "/seasons")["prepare"]             # what the setup page reads next

    with Session(engine) as session:
        stored = system_status.read(session, replay_data.STATUS_KEY)
    assert free and (answer["season"], answer["status"], answer["step"]) == (LIVE, "running", None)
    assert polled["status"] == "running"                        # not the old "done": the page keeps polling
    assert (stored["season"], stored["status"]) == (2019, "done")           # the record itself is untouched
    assert get(app[0], "/seasons")["prepare"]["status"] == "done"           # and reads as itself once the lock is free
    assert not replay_data._prepare_lock.locked()               # and nothing was started


# ---------------- live only ----------------

def test_a_live_only_league_waits_for_the_real_games(app):
    client, engine = app
    game = _league(client, live=True)
    summary = _open_at(client, game, FIRST_SIM)

    status, detail = refused(client, game + "/advance", {"step": "play", "week": FIRST_SIM})
    _real_through(engine, FIRST_SIM)
    refreshed = _refresh(client, game)["game"]

    assert summary["settings"]["live_only"] is True
    assert summary["next_action"] == {"step": "refresh", "label": f"Refresh for week {FIRST_SIM}"}
    assert (status, detail) == (422, f"Week {FIRST_SIM}'s NFL games are not final yet: refresh when they are.")
    assert refreshed["next_action"]["step"] == "play" and refreshed["sim_from"] == FIRST_SIM + 1
    post(client, game + "/advance", {"step": "play", "week": FIRST_SIM})


def test_only_the_live_season_can_be_a_live_league(client):
    assert refused(client, "/games", {"season": LIVE + 1, "live": True}) == (
        422, "Only the season in progress can be a live league.")
    assert get(client, _league(client, draft=False))["settings"]["live_only"] is False


def test_an_old_save_without_live_only_still_loads():
    saved = json.loads(rs.to_json(rs.Settings(season=LIVE, sim_from=FIRST_SIM)))
    del saved["live_only"]

    assert rs.settings_from_json(json.dumps(saved)).live_only is False


# ---------------- continuity ----------------

def test_a_rostered_player_missing_from_the_rebuilt_pool_stays_loadable(app, monkeypatch):
    client, engine = app
    game = _league(client)
    gone = get(client, game + "/team")["results"][0]["player"]["id"]
    real = sim_setup.season_data

    def without(*args, **kwargs):
        data = real(*args, **kwargs)
        return replace(data, players=MappingProxyType({pid: p for pid, p in data.players.items() if pid != gone}))

    monkeypatch.setattr(sim_setup, "season_data", without)
    _real_through(engine, FIRST_SIM)
    _refresh(client, game)

    assert gone in _frozen(engine, game).players
    assert any(row["player"]["id"] == gone for row in get(client, game + "/team")["results"])
    assert get(client, f"{game}/players/{gone}")["player"]["player"]["id"] == gone


def test_an_old_player_with_no_record_left_is_kept_listed():
    ghost = PoolPlayer(990001, "Gone Guy", "QB")
    old = replace(FULL, players=MappingProxyType({**FULL.players, ghost.player_id: ghost}))

    kept = replay_refresh.carry_over(old, FULL, FIRST_SIM)

    assert kept.players[ghost.player_id] == ghost and ghost.player_id in kept.as_of(FIRST_SIM).players


def test_a_league_that_started_now_keeps_the_adp_it_drafted_on(app):
    client, engine = app
    game = _league(client, start="now")
    old = _frozen(engine, game)
    _real_through(engine, FIRST_SIM)

    _refresh(client, game)

    new = _frozen(engine, game)
    assert {pid: (p.adp, p.adp_stdev) for pid, p in old.players.items()} == {
        pid: (new.players[pid].adp, new.players[pid].adp_stdev) for pid in old.players}
    assert new.scoring_adp == old.scoring_adp


def test_the_last_real_week_makes_it_a_replay_played_to_its_end(app):
    client, engine = app
    game = _league(client, teams=8)
    _real_through(engine, FULL.last_week)

    answer = _refresh(client, game)

    data = _frozen(engine, game)
    assert answer["refreshed"] == {"from_week": FIRST_SIM, "through": FULL.last_week}
    assert (answer["game"]["kind"], answer["game"]["sim_from"]) == ("replay", None)
    assert answer["game"]["refresh"] == {"allowed": False, "reason": None}
    assert dict(data.actual) == {key: value for key, value in FULL.actual.items()}
    while (summary := get(client, game))["phase"] != "complete":
        step = "wednesday" if summary["phase"] == "waivers" else "play"
        post(client, game + "/advance", {"step": step, "week": summary["week"]})
    assert summary["champion"] is not None


# ---------------- no hindsight ----------------

def test_a_refreshed_leagues_screens_never_show_its_unplayed_weeks(app):
    client, engine = app
    game = _league(client, seed=32, draft_slot=5)
    _real_through(engine, FIRST_SIM)
    _refresh(client, game)
    leak = FIRST_SIM + 1                                        # the first simulated week now
    _open_at(client, game, leak)
    data = _frozen(engine, game)
    shaken = fakes.future_changed(data, after_week=leak)

    mine = _snapshot(client, game)
    with Session(engine) as session:
        session.get(ReplaySeasonData, _id(game)).blob = replay_blob.dumps(shaken)
        session.commit()
    replay_blob.clear_cache()
    theirs = _snapshot(client, game)

    assert len(mine) > 20 and [name for name in mine if json.dumps(mine[name]) != json.dumps(theirs[name])] == []
