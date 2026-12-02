"""Replay League ages: the birth-date cache step (services/replay_birth_dates.py, no network: the loader is patched),
SeasonData.age and rookie_pick as replay_pool builds them (replay_dynasty_lists), the data version following the
cache, a simulated future season's ages (sim_setup.dynasty_fields), and the blob keeping both fields."""
import json
import zlib
from dataclasses import replace
from datetime import date
from types import MappingProxyType

import pytest
from sqlalchemy import create_engine, delete, insert
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from database.models import Base, PlayerStatsWeekly, ReplayAdp
from services import (replay_birth_dates, replay_blob, replay_pool, replay_readiness, replay_rookie_order, sim_draft_picks,
                      sim_setup)
from services.replay_dynasty_lists import ROOKIE_AGE
from services.sim_next_year import ROOKIE_ID_BASE
from services.sim_offseason import Rookie
from tests import replay_fakes as fakes

SEASON = fakes.SEASON
BORN = fakes.player_id("WR", 1)            # a birth date in the cache
DRAFT_ONLY = fakes.player_id("RB", 2)      # no birth date: his age at the draft
UNKNOWN = fakes.player_id("TE", 3)         # neither
ROOKIE = fakes.player_id("WR", 40)         # on this season's rookie list
SOPHOMORE = fakes.player_id("RB", 40)      # on last season's


@pytest.fixture
def caches(tmp_path, monkeypatch):
    monkeypatch.setattr(replay_birth_dates, "BIRTHS_CACHE", tmp_path / "birth_dates.json")
    monkeypatch.setattr(sim_draft_picks, "PICKS_CACHE", tmp_path / "draft_picks.json")
    return tmp_path


def _write_births(births: dict[int, str], downloaded: date = date(SEASON, 10, 1)) -> None:
    replay_birth_dates.BIRTHS_CACHE.write_text(json.dumps({"downloaded": downloaded.isoformat(), "births": {
        f"00-RPL{pid}": born for pid, born in births.items()}}), encoding="utf-8")


# ---------------- the cache step ----------------

def test_the_step_downloads_once_per_season_and_a_build_never_downloads(caches, monkeypatch):
    calls = []
    monkeypatch.setattr(replay_birth_dates, "_download", lambda: calls.append(1) or {"births": {"00-A": "2000-09-02"}})

    assert replay_birth_dates.cached_birth_dates() == {}                         # no cache: no ages, no error
    assert replay_birth_dates.load_birth_dates(SEASON) == {"players": 1}
    assert replay_birth_dates.load_birth_dates(SEASON)["skipped"] and len(calls) == 1
    assert replay_birth_dates.load_birth_dates(SEASON, force=True) == {"players": 1} and len(calls) == 2
    assert replay_birth_dates.cached_birth_dates() == {"00-A": date(2000, 9, 2)}


def test_a_failed_download_is_an_error_type_and_a_bad_file_reads_as_none(caches, monkeypatch):
    def boom():
        raise ConnectionError("https://secret.example/key")
    monkeypatch.setattr(replay_birth_dates, "_download", boom)

    assert replay_birth_dates.load_birth_dates(SEASON) == {"errors": {"birth_dates": "ConnectionError"}}
    replay_birth_dates.BIRTHS_CACHE.write_text("{not json", encoding="utf-8")
    assert replay_birth_dates.cached_birth_dates() == {}


def test_age_is_whole_years_on_september_first():
    assert replay_birth_dates.age_on(date(2000, 9, 1), 2024) == 24
    assert replay_birth_dates.age_on(date(2000, 9, 2), 2024) == 23


# ---------------- SeasonData.age and rookie_pick ----------------

@pytest.fixture
def db(caches):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        fakes.seed_db(session, fakes.fake_season())
        session.execute(delete(ReplayAdp).where(ReplayAdp.format == "rookie"))
        session.execute(insert(ReplayAdp), [
            {"season": SEASON, "player_id": ROOKIE, "format": "rookie", "adp": 2.5, "source": "ffc"},
            {"season": SEASON, "player_id": UNKNOWN, "format": "rookie", "adp": 1.5, "source": "ffc"},
            {"season": SEASON - 1, "player_id": SOPHOMORE, "format": "rookie", "adp": 4.0, "source": "ffc"}])
        session.execute(insert(PlayerStatsWeekly), [
            {"player_id": SOPHOMORE, "season": SEASON - 1, "week": week, "season_type": "REG"} for week in (1, 2, 3)])
        session.commit()
        replay_pool.clear_cache()
        yield session
    engine.dispose()


def test_the_season_carries_ages_from_birth_dates_then_the_draft_age(db):
    _write_births({BORN: "1999-09-02"})
    sim_draft_picks.PICKS_CACHE.write_text(json.dumps({"downloaded": date(SEASON, 10, 1).isoformat(), "rows": [
        {"season": SEASON - 3, "pick": 9, "team": "KC", "gsis_id": f"00-RPL{DRAFT_ONLY}", "position": "RB",
         "pfr_player_name": "x", "age": 21}]}), encoding="utf-8")

    data = replay_pool.load_season_data(db, SEASON, "half")

    assert data.age[BORN] == SEASON - 1999 - 1 and data.age[DRAFT_ONLY] == 24
    assert UNKNOWN not in data.age


def test_a_missing_cache_means_no_ages(db):
    assert replay_pool.load_season_data(db, SEASON, "half").age == {}


def test_draft_capital_is_the_place_on_his_rookie_list_and_last_seasons_games(db):
    data = replay_pool.load_season_data(db, SEASON, "half")

    assert data.rookie_pick[UNKNOWN] == (1.0, 0) and data.rookie_pick[ROOKIE] == (2.0, 0)
    assert data.rookie_pick[SOPHOMORE] == (1.0, 3)


def test_the_data_version_follows_the_birth_dates(db):
    before = replay_readiness.data_version(db, SEASON)
    _write_births({BORN: "1999-09-02"})
    assert replay_readiness.data_version(db, SEASON) != before


# ---------------- a season simulated whole, and the blob ----------------

def test_a_future_season_ages_everyone_a_year_and_gives_rookies_their_file_or_usual_age():
    named, plain = ROOKIE_ID_BASE + 2027_001, ROOKIE_ID_BASE + 2027_002
    base = fakes.fake_season()
    last = replace(base, age=MappingProxyType({BORN: 25}), experience=MappingProxyType({ROOKIE: 0}),
                   rookie_pick=MappingProxyType({ROOKIE: (3.0, 0)}))
    players = {**base.players, named: replace(base.players[ROOKIE], player_id=named, adp=30.0),
               plain: replace(base.players[SOPHOMORE], player_id=plain, adp=20.0)}
    future = replace(base, players=MappingProxyType(players))
    rookies = {named: Rookie("A", "WR", "KC", 1, "X", age=21), plain: Rookie("B", "RB", "KC", 2, "X")}

    found = sim_setup.dynasty_fields(future, last, rookies)

    assert found.age[BORN] == 26 and found.age[named] == 21 and found.age[plain] == ROOKIE_AGE["RB"]
    played = sum(1 for pid, _ in last.actual if pid == ROOKIE)
    assert found.rookie_pick == {ROOKIE: (3.0, played), plain: (1.0, 0), named: (2.0, 0)}


def test_the_blob_keeps_ages_and_draft_capital_and_an_old_save_loads_without_them():
    data = replace(fakes.fake_season(), age=MappingProxyType({BORN: 24}),
                   rookie_pick=MappingProxyType({ROOKIE: (2.0, 5)}))

    back = replay_blob.loads(replay_blob.dumps(data))
    assert dict(back.age) == {BORN: 24} and dict(back.rookie_pick) == {ROOKIE: (2.0, 5)} and not back.dynasty

    payload = json.loads(replay_blob._unpack(replay_blob.dumps(data)))
    for name in ("age", "rookie_pick", "dynasty"):
        payload.pop(name)
    old = replay_blob.loads(zlib.compress(json.dumps(payload).encode()))
    assert old.age == {} and old.rookie_pick == {}


def test_a_class_with_no_rookie_list_is_placed_by_nfl_draft_pick_among_backs_receivers_and_tight_ends(db):
    quarterback = fakes.player_id("QB", 30)
    db.execute(delete(ReplayAdp).where(ReplayAdp.season == SEASON, ReplayAdp.format == "rookie"))
    db.commit()
    sim_draft_picks.PICKS_CACHE.write_text(json.dumps({"downloaded": date(SEASON, 10, 1).isoformat(), "rows": [
        {"season": SEASON, "pick": pick, "team": "KC", "gsis_id": f"00-RPL{pid}", "position": "WR",
         "pfr_player_name": "x", "age": 21} for pid, pick in ((ROOKIE, 40), (UNKNOWN, 10), (quarterback, 1))]}), encoding="utf-8")

    data = replay_pool.load_season_data(db, SEASON, "half")

    assert data.rookie_pick[UNKNOWN] == (1.0, 0) and data.rookie_pick[ROOKIE] == (2.0, 0)
    assert data.rookie_pick[SOPHOMORE] == (1.0, 3)                  # last season's list still places him
    assert data.experience[quarterback] == 0 and quarterback not in data.rookie_pick   # QBs: no stand-in


def test_a_drafted_rookie_a_listed_class_leaves_out_takes_the_place_his_pick_usually_gets(db):
    left_out = fakes.player_id("WR", 41)                            # a top-10 NFL pick FFC's list does not name
    sim_draft_picks.PICKS_CACHE.write_text(json.dumps({"downloaded": date(SEASON, 10, 1).isoformat(), "rows": [
        {"season": SEASON, "pick": pick, "team": "KC", "gsis_id": f"00-RPL{pid}", "position": "WR",
         "pfr_player_name": "x", "age": 21} for pid, pick in ((ROOKIE, 40), (left_out, 10))]}), encoding="utf-8")

    data = replay_pool.load_season_data(db, SEASON, "half")

    assert data.rookie_pick[left_out] == (round(replay_rookie_order.place("WR", 10), 2), 0)
    assert data.rookie_pick[ROOKIE] == (2.0, 0) and data.rookie_pick[UNKNOWN] == (1.0, 0)   # the list's own places


def test_an_undrafted_player_counts_his_seasons_from_his_nflverse_rookie_season(db):
    undrafted = fakes.player_id("RB", 5)                            # no draft pick, on no rookie list
    replay_birth_dates.BIRTHS_CACHE.write_text(json.dumps({"downloaded": date(SEASON, 10, 1).isoformat(), "births": {},
        "rookie_seasons": {f"00-RPL{undrafted}": SEASON - 4, f"00-RPL{ROOKIE}": SEASON + 1}}), encoding="utf-8")

    data = replay_pool.load_season_data(db, SEASON, "half")

    assert data.experience[undrafted] == 4
    assert data.experience[ROOKIE] == 0                             # a later rookie season never counts: his list's


def test_a_cache_without_rookie_seasons_is_downloaded_once_more(caches, monkeypatch):
    _write_births({BORN: "1999-09-02"})                              # saved before rookie seasons were kept
    calls = []
    monkeypatch.setattr(replay_birth_dates, "_download", lambda: calls.append(1) or {
        "births": {"00-A": "2000-09-02"}, "rookie_seasons": {"00-A": 2022}})

    assert replay_birth_dates.load_birth_dates(SEASON) == {"players": 1}
    assert replay_birth_dates.load_birth_dates(SEASON)["skipped"] and len(calls) == 1
    assert replay_birth_dates.cached_rookie_seasons() == {"00-A": 2022}


def test_a_player_outside_the_pool_keeps_his_age_and_experience_for_a_league_that_carries_him(db):
    from database.models import Player

    retired = Player(full_name="Gone Retired", position="TE", gsis_id="00-GONE")
    db.add(retired)
    db.commit()
    replay_birth_dates.BIRTHS_CACHE.write_text(json.dumps({"downloaded": date(SEASON, 10, 1).isoformat(),
        "births": {"00-GONE": "1990-01-01"}, "rookie_seasons": {"00-GONE": 2011}}), encoding="utf-8")

    data = replay_pool.load_season_data(db, SEASON, "half")

    assert retired.id not in data.players and retired.id not in data.rookie_pick
    assert data.age[retired.id] == SEASON - 1990 and data.experience[retired.id] == SEASON - 2011
