"""A dynasty league's data on demand (services/replay_dynasty_data.ensure, league_seasons) and auto_update's pass over
the dynasty leagues' seasons: FFC's lists, the draft picks and birth dates caches, each loaded once; failures by type
and retried; off in every other test (conftest). No network: FFC is the fake Sites, nflverse a stub."""
import json
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from database.models import ReplayAdp
from services import auto_update, replay_birth_dates, replay_data, replay_dynasty_data, replay_state as rs, sim_draft_picks
from services.sim_draft_picks import draft_picks as real_draft_picks   # before the db fixture stubs it
from tests import replay_fakes as fakes
from tests.test_replay_data import SEASON, Sites, db  # noqa: F401 (fixture)
from tests.test_replay_dynasty_data import DYNASTY, ROOKIE, client, ffc_paths

MW1 = {"season": SEASON, "pick": 1, "team": "ARI", "gsis_id": "00-MW1", "position": "WR",
       "pfr_player_name": "Mike Williams", "college": "-", "age": 22}


def picks(seasons: list[int]) -> list[dict]:
    """nflverse's answer: a first pick in every class asked for, Mike Williams in SEASON's."""
    return [MW1 if season == SEASON else {**MW1, "season": season, "gsis_id": f"00-X{season}"} for season in seasons]

STATE = fakes.drafted_state()                           # any saved state: league_seasons reads only the settings


@pytest.fixture
def online(monkeypatch, tmp_path):
    """ensure switched on, with nflverse stubbed and both caches in tmp_path: the downloads made, by kind."""
    made: list[str] = []
    monkeypatch.setattr(replay_dynasty_data, "ENABLED", True)
    monkeypatch.setattr(replay_dynasty_data, "_tried", {})
    monkeypatch.setattr(sim_draft_picks, "PICKS_CACHE", tmp_path / "draft_picks.json")
    monkeypatch.setattr(sim_draft_picks, "_today", lambda: date(SEASON, 12, 1))
    monkeypatch.setattr(sim_draft_picks, "_download", lambda seasons: made.append("picks") or picks(seasons))
    monkeypatch.setattr(replay_birth_dates, "_download", lambda: made.append("births") or {"births": {"00-MW1": "1997-01-01"}})
    return made


def test_it_is_off_unless_switched_on_so_no_test_reaches_the_network(db):
    sites = Sites(formats={"dynasty": DYNASTY, "rookie": ROOKIE})

    assert replay_dynasty_data.ensure(db, SEASON, client(sites)) == {"skipped": "downloads off"}
    assert sites.requests == []


def test_it_loads_the_lists_the_draft_picks_and_the_birth_dates_once(db, online, monkeypatch):
    monkeypatch.setattr(sim_draft_picks, "draft_picks", real_draft_picks)       # the db fixture stubbed it
    sites = Sites(formats={"dynasty": DYNASTY, "rookie": ROOKIE})

    first = replay_dynasty_data.ensure(db, SEASON, client(sites))
    asked = ffc_paths(sites)
    sites.requests.clear()
    second = replay_dynasty_data.ensure(db, SEASON, client(sites))

    assert first["errors"] == {} and asked == ["dynasty", "rookie"] and online == ["picks", "births"]
    assert set(db.scalars(select(ReplayAdp.format).where(ReplayAdp.season == SEASON))) >= {"dynasty", "rookie"}
    assert MW1 in json.loads(sim_draft_picks.PICKS_CACHE.read_text())["rows"]
    assert second["dynasty_adp"]["skipped"] is True and second["birth_dates"]["skipped"] is True
    assert ffc_paths(sites) == [] and online == ["picks", "births"]          # nothing asked for again


def test_a_failure_is_reported_by_type_and_the_other_steps_still_run(db, online, monkeypatch):
    monkeypatch.setattr(replay_dynasty_data, "load_dynasty_adp", lambda *args, **kwargs: 1 / 0)

    found = replay_dynasty_data.ensure(db, SEASON, client(Sites()))

    assert found["errors"] == {"dynasty_adp": "ZeroDivisionError"} and "draft_picks" in found and "births" in online


def test_a_request_waits_ten_seconds_once_per_list_and_the_background_pass_takes_its_time(db, online, monkeypatch):
    built: list[dict] = []

    class Recorded:
        def __init__(self, **kwargs):
            built.append(kwargs)

        def close(self) -> None:
            pass

    monkeypatch.setattr(replay_dynasty_data, "HistoryClient", Recorded)
    monkeypatch.setattr(replay_dynasty_data, "load_dynasty_adp", lambda *args, **kwargs: {})

    replay_dynasty_data.ensure(db, SEASON, quick=True)
    replay_dynasty_data.ensure(db, SEASON)

    assert [(kw.get("timeout"), kw.get("attempts")) for kw in built] == [
        (replay_dynasty_data.QUICK_TIMEOUT_SECONDS, 1), (None, None)]


def test_the_history_client_tries_as_often_and_waits_as_long_as_it_is_told():
    import httpx

    from integrations.adp_history import HistoryClient, HistoryError

    seen: list[float] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"]["read"])
        return httpx.Response(500)

    quick = HistoryClient(httpx.Client(transport=httpx.MockTransport(refuse)), pause=0, timeout=10.0, attempts=1)
    with pytest.raises(HistoryError):
        quick.get_json("list", "https://example.test/adp")

    assert seen == [10.0]


def test_a_request_does_not_repeat_an_nflverse_download_that_just_failed_and_the_background_pass_does(db, online, monkeypatch):
    tries: list[str] = []
    monkeypatch.setattr(replay_dynasty_data, "load_dynasty_adp", lambda *args, **kwargs: {})
    monkeypatch.setattr(replay_dynasty_data, "load_draft_picks",
                        lambda season: tries.append("picks") or {"errors": {"draft_picks": "TimeoutError"}})
    monkeypatch.setattr(replay_birth_dates, "load_birth_dates", lambda season: tries.append("births") or 1 / 0)

    first = replay_dynasty_data.ensure(db, SEASON, client(Sites()), quick=True)
    again = replay_dynasty_data.ensure(db, SEASON, client(Sites()), quick=True)
    other = replay_dynasty_data.ensure(db, SEASON + 1, client(Sites()), quick=True)
    patient = replay_dynasty_data.ensure(db, SEASON, client(Sites()))

    assert first["errors"] == {"draft_picks": "TimeoutError", "birth_dates": "ZeroDivisionError"}   # by type, both ran
    assert again["draft_picks"] == again["birth_dates"] == {"skipped": "tried a moment ago"} and again["errors"] == {}
    assert other["errors"] == first["errors"] and patient["errors"] == first["errors"]
    assert tries == ["picks", "births"] * 3


def test_one_download_settles_every_class_so_the_next_season_asks_for_nothing(db, online, monkeypatch):
    monkeypatch.setattr(sim_draft_picks, "draft_picks", real_draft_picks)       # the db fixture stubbed it
    monkeypatch.setattr(replay_dynasty_data, "load_dynasty_adp", lambda *args, **kwargs: {})

    replay_dynasty_data.ensure(db, SEASON - 3, client(Sites()))        # `_today` is December of SEASON
    replay_dynasty_data.ensure(db, SEASON, client(Sites()))

    assert online.count("picks") == 1


def test_a_league_on_a_simulated_future_loads_the_season_it_is_built_from(monkeypatch):
    from api import replay_routes
    from services import sim_setup

    asked: list[tuple[int, bool]] = []
    monkeypatch.setattr(replay_dynasty_data, "ensure", lambda session, season, quick=False: asked.append((season, quick)))
    monkeypatch.setattr(sim_setup, "source", lambda session: (SEASON - 1, 12))
    replay_routes.ensure_dynasty(None, SEASON, sim_setup.FUTURE)
    replay_routes.ensure_dynasty(None, SEASON - 1, sim_setup.LIVE)
    monkeypatch.setattr(sim_setup, "source", lambda session: None)
    replay_routes.ensure_dynasty(None, SEASON, sim_setup.FUTURE)

    assert asked == [(SEASON - 1, True), (SEASON - 1, True)]           # the source season; nothing without one


def test_league_seasons_are_the_real_seasons_dynasty_leagues_are_on(session):
    for name, settings in (("a", fakes.fake_settings(mode="dynasty")), ("b", fakes.fake_settings(mode="keeper")),
                           ("c", fakes.fake_settings(mode="dynasty", sim_from=5)),
                           ("d", fakes.fake_settings(mode="dynasty", season=2019))):
        rs.create(session, name, settings, STATE, 1)

    assert replay_dynasty_data.league_seasons(session) == sorted({fakes.fake_settings().season, 2019})


def test_auto_update_fills_in_each_dynasty_leagues_season_unless_an_import_runs(engine, seeded, monkeypatch):
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with Session(engine) as session:
        rs.create(session, "dyn", fakes.fake_settings(mode="dynasty", season=2019), STATE, 1)
    asked: list[int] = []
    monkeypatch.setattr(replay_dynasty_data, "ensure",
                        lambda session, season: asked.append(season) or {"errors": {"birth_dates": "OSError"}})
    result = auto_update.UpdateResult()

    auto_update._dynasty_data(factory, result)
    with replay_data.exclusive():                       # a season import holds the lock: skipped this time
        auto_update._dynasty_data(factory, auto_update.UpdateResult())

    assert asked == [2019] and result.ok and result.notes == [
        "2019 dynasty league data incomplete (birth_dates); will retry"]
