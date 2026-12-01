"""Replay League: the dynasty fields replay_pool builds (SeasonData.dynasty_adp, rookie_adp, experience) from the
stored lists and the cached draft picks, and the data version that makes a new league see them."""
import json
from datetime import date

import pytest
from sqlalchemy import create_engine, delete, insert
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from database.models import Base, ReplayAdp
from services import replay_adp_format, replay_pool, replay_readiness, sim_draft_picks
from tests import replay_fakes as fakes

SEASON = fakes.SEASON
DRAFTED_EARLY = fakes.player_id("WR", 1)       # drafted two seasons ago
DRAFTED_NOW = fakes.player_id("RB", 60)        # drafted this season
UNDRAFTED_LAST = fakes.player_id("WR", 70)     # undrafted, on last season's rookie list
UNDRAFTED_NOW = fakes.player_id("TE", 20)      # undrafted, on this season's rookie list
LISTED_LATER = fakes.player_id("RB", 70)       # on next season's rookie list: not a rookie yet
PLAYED_ONLY = fakes.player_id("WR", 2)         # games and stats this season, on no list: unknown


def _adp(season: int, pid: int, fmt: str, adp: float) -> dict:
    return {"season": season, "player_id": pid, "format": fmt, "adp": adp, "source": "ffc"}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(sim_draft_picks, "PICKS_CACHE", tmp_path / "draft_picks.json")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        fakes.seed_db(session, fakes.fake_season())
        session.execute(delete(ReplayAdp).where(ReplayAdp.format == "rookie"))      # seed_db's own class: not this test's
        session.execute(insert(ReplayAdp), [
            _adp(SEASON, DRAFTED_EARLY, "dynasty", 1.0), _adp(SEASON, DRAFTED_NOW, "dynasty", 2.0),
            _adp(SEASON, DRAFTED_NOW, "rookie", 1.0), _adp(SEASON, UNDRAFTED_NOW, "rookie", 2.0),
            _adp(SEASON - 1, UNDRAFTED_LAST, "rookie", 9.0), _adp(SEASON + 1, LISTED_LATER, "rookie", 3.0)])
        session.commit()
        replay_pool.clear_cache()
        yield session
    engine.dispose()


def write_picks(rows: list[tuple[int, int]]) -> None:
    sim_draft_picks.PICKS_CACHE.write_text(json.dumps({"downloaded": date(SEASON + 1, 1, 1).isoformat(), "rows": [
        {"season": season, "pick": 1, "team": "KC", "gsis_id": f"00-RPL{pid}", "position": "WR",
         "pfr_player_name": "x"} for season, pid in rows]}), encoding="utf-8")


def test_the_season_carries_its_two_lists_and_everyones_experience(db):
    write_picks([(SEASON - 2, DRAFTED_EARLY), (SEASON, DRAFTED_NOW)])

    data = replay_pool.load_season_data(db, SEASON, "half")

    assert dict(data.dynasty_adp) == {DRAFTED_EARLY: 1.0, DRAFTED_NOW: 2.0}
    assert dict(data.rookie_adp) == {DRAFTED_NOW: 1.0, UNDRAFTED_NOW: 2.0}
    assert dict(data.experience) == {DRAFTED_EARLY: 2, DRAFTED_NOW: 0, UNDRAFTED_LAST: 1, UNDRAFTED_NOW: 0}
    assert PLAYED_ONLY not in data.experience and LISTED_LATER not in data.experience   # never from his games
    assert data.as_of(0).experience == data.experience
    assert data.adp_format == replay_adp_format.stored(db, SEASON, "half") == "ppr"     # never drafted "from"


def test_without_the_cache_only_the_rookie_lists_tell_experience(db):
    data = replay_pool.load_season_data(db, SEASON, "half")

    assert dict(data.experience) == {DRAFTED_NOW: 0, UNDRAFTED_LAST: 1, UNDRAFTED_NOW: 0}


def test_a_new_cache_or_a_changed_earlier_rookie_list_makes_a_new_league_read_the_season_again(db):
    first = replay_pool.load_season_data(db, SEASON, "half")
    write_picks([(SEASON - 2, DRAFTED_EARLY)])
    cached = replay_pool.load_season_data(db, SEASON, "half")
    db.execute(delete(ReplayAdp).where(ReplayAdp.season == SEASON - 1, ReplayAdp.player_id == UNDRAFTED_LAST))
    db.execute(insert(ReplayAdp), [_adp(SEASON - 3, fakes.player_id("QB", 30), "ppr", 1.0)])   # max id unchanged
    db.commit()
    db.execute(delete(ReplayAdp).where(ReplayAdp.season == SEASON - 3))
    db.commit()
    dropped = replay_pool.load_season_data(db, SEASON, "half")

    assert cached is not first and cached.experience[DRAFTED_EARLY] == 2
    assert dropped is not cached and UNDRAFTED_LAST not in dropped.experience


def test_readiness_says_whether_the_lists_are_stored_and_they_count_for_no_draft(db):
    before = replay_readiness.readiness(db, SEASON)
    db.execute(delete(ReplayAdp).where(ReplayAdp.format.in_(replay_adp_format.DYNASTY_LISTS)))
    db.commit()
    after = replay_readiness.readiness(db, SEASON)

    assert (before["dynasty_adp"], before["rookie_adp"]) == (True, True)
    assert (after["dynasty_adp"], after["rookie_adp"]) == (False, False)
    assert before["adp_players"] == after["adp_players"] and after["ready"] is True
