"""Replay League dynasty import (services/replay_dynasty_data.py): FFC's dynasty and rookie lists stored as
published, under their own formats, with no MFL tail and no borrowed players; "no data" remembered; draft picks
downloaded into their cache (no network)."""
import pytest
from sqlalchemy import select

from database.models import Player, ReplayAdp
from integrations import adp_history
from integrations.adp_history import HistoryClient, HistoryError
from services import replay_adp_format, replay_data, replay_dynasty_data, replay_pool, sim_draft_picks, system_status
from tests.test_replay_data import SEASON, Sites, db  # noqa: F401 (fixture)

DYNASTY = {"status": "Success", "meta": {"type": "Dynasty", "teams": 12}, "players": [
    {"name": "Christian McCaffrey", "position": "RB", "team": "SF", "adp": 2.0, "stdev": 1.0},
    {"name": "Mike Williams", "position": "WR", "team": "LAC", "adp": 50.0, "stdev": 4.0},
    {"name": "Nobody Unknown", "position": "WR", "team": "FA", "adp": 60.0, "stdev": 4.0}]}
ROOKIE = {"status": "Success", "meta": {"type": "Dynasty Rookie", "teams": 12}, "players": [
    {"name": "Mike Williams", "position": "WR", "team": "LAC", "adp": 1.5, "stdev": 0.5}]}
NO_DATA = {"status": "Error", "errors": "No ADP data found."}


def client(sites: Sites) -> HistoryClient:
    return HistoryClient(sites.client(), pause=0)


def stored(session, fmt: str) -> dict[str, tuple[float, str]]:
    rows = session.execute(select(Player.gsis_id, ReplayAdp.adp, ReplayAdp.source).join(
        ReplayAdp, ReplayAdp.player_id == Player.id).where(ReplayAdp.season == SEASON, ReplayAdp.format == fmt))
    return {gsis: (adp, source) for gsis, adp, source in rows}


def ffc_paths(sites: Sites) -> list[str]:
    return [r.url.path.rsplit("/", 1)[-1] for r in sites.requests if "fantasyfootballcalculator" in r.url.host]


def test_both_lists_are_stored_as_published_without_an_mfl_tail_or_borrowed_players(db):
    sites = Sites(formats={"dynasty": DYNASTY, "rookie": ROOKIE})
    replay_data.load_adp(db, SEASON, client(sites))                # the draft lists first: MFL tail, borrowing

    summary = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites))

    assert stored(db, "dynasty") == {"00-CMC": (2.0, "ffc"), "00-MW1": (50.0, "ffc")}
    assert stored(db, "rookie") == {"00-MW1": (1.5, "ffc")}         # rookies only: nobody borrowed from the others
    assert summary["dynasty"]["matched"] == "2/3" and summary["dynasty"]["unmatched"] == ["Nobody Unknown (WR, 60.0)"]
    assert summary["errors"] == {} and set(stored(db, "ppr")) > set(stored(db, "dynasty"))   # PPR keeps its tail
    assert replay_adp_format.stored(db, SEASON, "ppr") == "ppr"     # never a list a league drafts from
    assert replay_pool.readiness(db, SEASON)["dynasty_adp"] is True


def test_a_list_drafted_after_the_season_began_is_not_stored(db, monkeypatch):
    """The season in progress: FFC's current-year lists cover drafts made after its first games."""
    late = {**DYNASTY, "meta": {**DYNASTY["meta"], "start_date": f"{SEASON}-09-05", "end_date": f"{SEASON}-10-05"}}
    early = {**ROOKIE, "meta": {**ROOKIE["meta"], "end_date": f"{SEASON}-09-01"}}
    monkeypatch.setattr(replay_dynasty_data, "kickoff", lambda session, season: f"{season}-09-08")

    summary = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(Sites(formats={"dynasty": late, "rookie": early})))

    assert summary["no_data"] == ["dynasty"] and summary["errors"] == {}
    assert stored(db, "dynasty") == {} and stored(db, "rookie") == {"00-MW1": (1.5, "ffc")}


def test_a_second_run_asks_nothing_and_a_forced_one_asks_again(db):
    sites = Sites(formats={"dynasty": DYNASTY, "rookie": ROOKIE})
    replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites))
    sites.requests.clear()

    again = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites))
    forced = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites), force=True)

    assert again["skipped"] is True and ffc_paths(sites) == ["dynasty", "rookie"]
    assert forced["rookie"]["rows"] == 1


def test_a_list_stored_by_an_older_matcher_is_fetched_once_more_outside_a_request(db):
    sites = Sites(formats={"dynasty": DYNASTY, "rookie": ROOKIE})
    replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites))
    assert replay_data.matched_with(db, SEASON) == adp_history.MATCHER_VERSION
    system_status.record(db, replay_data.MATCHER_KEY, {})            # stored before the marker existed
    sites.requests.clear()

    in_request = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites), refresh=False)
    refreshed = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites))
    after = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites))

    assert in_request["skipped"] is True and refreshed["dynasty"]["rows"] == 2 and after["skipped"] is True
    assert ffc_paths(sites) == ["dynasty", "rookie"]                  # once, then never again
    assert replay_data.matched_with(db, SEASON) == adp_history.MATCHER_VERSION


def test_a_failed_refresh_keeps_the_old_marker_and_tries_again_next_run(db):
    replay_dynasty_data.load_dynasty_adp(db, SEASON, client(Sites(formats={"dynasty": DYNASTY, "rookie": ROOKIE})))
    system_status.record(db, replay_data.MATCHER_KEY, {})

    broken = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(Sites(broken="rookie", formats={"dynasty": DYNASTY})))

    assert broken["errors"] == {"adp ffc rookie": "HistoryError"} and replay_data.matched_with(db, SEASON) == 1
    assert stored(db, "rookie") == {"00-MW1": (1.5, "ffc")}            # the old list stays meanwhile


def test_ffc_spellings_the_old_matcher_missed_are_matched():
    assert adp_history.name_key("D'Wayne Eskridge") == adp_history.name_key("Dee Eskridge")


def test_a_list_ffc_does_not_have_is_remembered_until_a_forced_run_and_survives_the_draft_lists_step(db):
    sites = Sites(formats={"dynasty": DYNASTY, "rookie": NO_DATA})
    first = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites))
    nothing = stored(db, "rookie")
    replay_data.load_adp(db, SEASON, client(sites))                 # writes the same remembered key
    sites.requests.clear()

    second = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites))
    forced = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(Sites(formats={"dynasty": DYNASTY, "rookie": ROOKIE})),
                                                  force=True)

    assert first["no_data"] == ["rookie"] and first["errors"] == {} and nothing == {}
    assert second == {"skipped": True, "stored": ["dynasty"], "no_data": ["rookie"]} and ffc_paths(sites) == []
    assert forced["rookie"]["rows"] == 1
    assert "rookie" not in system_status.read(db, replay_data.ADP_NO_DATA_KEY)[str(SEASON)]


def test_a_failed_request_is_reported_by_type_and_retried_next_run(db):
    broken = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(Sites(broken="rookie",
                                                                           formats={"dynasty": DYNASTY})))
    sites = Sites(formats={"dynasty": DYNASTY, "rookie": ROOKIE})
    retried = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(sites))

    assert broken["errors"] == {"adp ffc rookie": "HistoryError"} and "no_data" not in broken
    assert ffc_paths(sites) == ["rookie"] and retried["rookie"]["rows"] == 1


def test_a_list_matching_nobody_keeps_what_is_stored(db):
    replay_dynasty_data.load_dynasty_adp(db, SEASON, client(Sites(formats={"dynasty": DYNASTY, "rookie": ROOKIE})))
    nobody = {**ROOKIE, "players": [{"name": "Nobody Unknown", "position": "WR", "adp": 1.0}]}

    found = replay_dynasty_data.load_dynasty_adp(db, SEASON, client(Sites(formats={"dynasty": DYNASTY, "rookie": nobody})),
                                                 force=True)

    assert found["errors"] == {"adp ffc rookie": "HistoryError"} and stored(db, "rookie") == {"00-MW1": (1.5, "ffc")}


def test_a_dynasty_list_of_another_type_is_refused():
    with pytest.raises(HistoryError, match="another format"):
        adp_history.parse_ffc({**DYNASTY, "meta": {"type": "PPR"}}, "dynasty")
    assert adp_history.parse_ffc(ROOKIE, "rookie")[0].adp == 1.5
    assert set(adp_history.FFC_DYNASTY) == set(replay_adp_format.DYNASTY_LISTS)
    assert not set(replay_adp_format.DYNASTY_LISTS) & set(replay_adp_format.FORMATS)


def test_draft_picks_are_cached_for_every_class_up_to_the_season_and_a_failure_is_reported_by_type(monkeypatch):
    asked = []
    monkeypatch.setattr(sim_draft_picks, "draft_picks", lambda seasons, refresh=False: asked.append(list(seasons))
                        or [{"season": 2019, "gsis_id": "00-A"}, {"season": 2018, "gsis_id": "00-B"}])

    found = replay_dynasty_data.load_draft_picks(2019)
    monkeypatch.setattr(sim_draft_picks, "draft_picks", lambda seasons, refresh=False: 1 / 0)
    failed = replay_dynasty_data.load_draft_picks(2019)

    assert asked == [list(range(replay_dynasty_data.FIRST_DRAFT, 2020))] and found == {"picks": 1, "classes": 2}
    assert failed == {"errors": {"draft_picks": "ZeroDivisionError"}}
