"""Sleeper as a live Week X source, its weight, the pre-kickoff free-source refresh, truthful expert labels."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy.orm import Session

from config import Settings
from database.models import ExternalApiCall, LearnedWeights, Player, WeeklySourceProjection
from integrations import espn, odds_api, sleeper_projections, yahoo_experts
from integrations.weekly_sources import PlayerMatcher, SourceError
from services import auto_update, weekly_refresh, weight_learning
from services.schedule_strength import Game, Schedule
from services.weekly_rankings import _Candidate, _labels, _load_sources

SEASON, WEEK = 2026, 7


def mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def sleeper_payload() -> list:
    def row(pid, first, last, position, team, **stats):
        return {"player_id": pid, "team": team, "opponent": "BAL", "stats": stats,
                "player": {"first_name": first, "last_name": last, "position": position, "team": "OLD"}}
    return [
        row("9999", "Ja'Marr", "Chase", "WR", "CIN", pts_ppr=22.1, rec=7.5, rec_yd=95.0, rec_td=0.7,
            rec_2pt=0.05, rush_yd=2.0, fum_lost=0.02, bonus_rec_wr=7.5),
        row("1", "Nobody", "Projected", "WR", "CIN", pts_ppr=0.0, rec=0.0),            # placeholder: skipped
        row("2", "Some", "Kicker", "K", "NE", pts_ppr=8.0, fgm=2.0),                    # not a Week X position
        "not a row",
    ]


# ---- The source -------------------------------------------------------------------------------

def test_sleeper_rows_map_stats_and_use_this_weeks_team(session, seeded):
    (row,) = sleeper_projections.weekly_rows(sleeper_payload(), SEASON, WEEK, PlayerMatcher(session))
    assert (row["player_id"], row["team"], row["opponent"], row["source"]) == (seeded["chase"], "CIN", "BAL", "sleeper")
    assert json.loads(row["stats"]) == {"rec": 7.5, "rec_yds": 95.0, "rec_tds": 0.7, "rush_yds": 2.0,
                                        "fumbles_lost": 0.02, "two_pt": 0.05}


def test_sleeper_matches_by_its_own_id_first(session, seeded):
    chase = session.get(Player, seeded["chase"])
    chase.sleeper_player_id = "9999"
    session.commit()
    payload = sleeper_payload()
    payload[0]["player"]["last_name"] = "Chase-Renamed"
    (row,) = sleeper_projections.weekly_rows(payload, SEASON, WEEK, PlayerMatcher(session))
    assert row["player_id"] == seeded["chase"]


def test_sleeper_refresh_stores_one_request_and_keeps_the_snapshot_on_errors(session, seeded):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=sleeper_payload())

    assert sleeper_projections.refresh(session, mock_client(handler), SEASON, WEEK) == 1
    assert len(seen) == 1 and seen[0].url.path == f"/projections/nfl/{SEASON}/{WEEK}"
    assert seen[0].url.params.get_list("position[]") == ["QB", "RB", "WR", "TE"]
    for response, message in ((httpx.Response(503), "HTTP 503"), (httpx.Response(200, json={"a": 1}), "unexpected"),
                              (httpx.Response(200, text="<html>"), "non-JSON"), (httpx.Response(200, json=[]), "no players")):
        with pytest.raises(SourceError, match=message):
            sleeper_projections.refresh(session, mock_client(lambda r, resp=response: resp), SEASON, WEEK)
    assert session.query(WeeklySourceProjection).filter_by(source="sleeper").count() == 1


def test_rankings_read_sleeper_as_a_whole_week_source(session, seeded):
    sleeper_projections.refresh(session, mock_client(lambda r: httpx.Response(200, json=sleeper_payload())), SEASON, WEEK)
    candidate = _load_sources(session, SEASON, WEEK, "ppr")[seeded["chase"]]
    assert candidate.sleeper["rec_yds"] == 95.0 and candidate.covers_week and candidate.team == "CIN"


def test_josh_and_hayden_label_names_whoever_ranked_the_player():
    def candidate(*experts):
        return _Candidate(1, "X", "WR", "CIN", expert_ranks={e: 3.0 for e in experts})
    assert _labels(candidate("7666"))["josh_hayden"] == "Hayden Winks (Yahoo)"
    assert _labels(candidate("1408", "7666"))["josh_hayden"] == "Josh & Hayden (Yahoo)"
    assert _labels(candidate(yahoo_experts.CONSENSUS))["josh_hayden"] == "Josh & Hayden (Yahoo)"


# ---- Weights ----------------------------------------------------------------------------------

def test_default_weights_sum_to_one_and_include_sleeper():
    assert sum(weight_learning.DEFAULT_WEIGHTS.values()) == pytest.approx(1.0)
    assert weight_learning.DEFAULT_WEIGHTS["sleeper"] == 0.20


def test_a_group_no_history_row_has_keeps_its_prior_weight():
    # History saved before Sleeper was a source: the fit learns the other four, Sleeper stays at its prior.
    samples = [weight_learning.Sample({"experts": 10.0 + i % 7, "espn": 9.0 + i % 5, "model": 8.0 + i % 3},
                                      11.0 + i % 7) for i in range(400)]
    fitted = weight_learning.fit_pooled(samples)
    assert fitted["sleeper"] == weight_learning.DEFAULT_WEIGHTS["sleeper"]
    assert sum(fitted.values()) == pytest.approx(1.0, abs=1e-3)
    assert fitted["experts"] > weight_learning.DEFAULT_WEIGHTS["experts"]       # the rows still teach the rest


def test_weights_learned_before_sleeper_get_its_default_share(session, seeded):
    old = {"vegas_props": 0.25, "experts": 0.45, "espn": 0.25, "model": 0.05}
    session.add(LearnedWeights(season=SEASON, week=6, rows=500, weights=json.dumps(old), optimal=json.dumps(old),
                               mae_before=5.0, mae_after=4.9))
    session.commit()
    weights, learned = weight_learning.effective_weights(session, SEASON, WEEK)
    assert learned is not None and weights["sleeper"] == pytest.approx(0.20, abs=0.005)
    assert weights["experts"] == pytest.approx(0.36, abs=0.005) and weights["model"] == weight_learning.MIN_WEIGHT
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-3)


# ---- Refresh before kickoff -------------------------------------------------------------------

def _fetchers(monkeypatch, calls):
    for source in (yahoo_experts.SOURCE, espn.SOURCE, sleeper_projections.SOURCE):
        monkeypatch.setitem(weekly_refresh.KICKOFF_SOURCES, source,
                            lambda *args, source=source: calls.append(source) or 3)


def test_kickoff_refresh_reads_free_sources_once_per_window_and_never_props(session, seeded, monkeypatch):
    calls = []
    _fetchers(monkeypatch, calls)
    monkeypatch.setattr(weekly_refresh.sleeper, "refresh_status", lambda *args: calls.append("status") or 5)
    monkeypatch.setattr(weekly_refresh, "_refresh_props", lambda *args: pytest.fail("props must not be bought"))
    settings = Settings(odds_api_key="k")
    http = mock_client(lambda r: httpx.Response(500))
    statuses = weekly_refresh.refresh_before_kickoff(session, SEASON, WEEK, settings, http=http)
    assert sorted(calls) == ["espn", "sleeper", "status", "yahoo_experts"]
    assert odds_api.SOURCE not in statuses and statuses["sleeper"]["state"] == "updated"
    # The rows a fetch stores mark it fresh for KICKOFF_GAP_MINUTES: a second kickoff 20 minutes later reuses them.
    now = datetime.now(timezone.utc)
    session.add_all([WeeklySourceProjection(season=SEASON, week=WEEK, source=s, player_name="x", fetched_at=now)
                     for s in weekly_refresh.KICKOFF_SOURCES])
    session.commit()
    calls.clear()
    again = weekly_refresh.refresh_before_kickoff(session, SEASON, WEEK, settings, http=http)
    assert calls == [] and {again[s]["state"] for s in weekly_refresh.KICKOFF_SOURCES} == {"fresh"}
    assert session.query(ExternalApiCall).filter_by(source=odds_api.SOURCE).count() == 0


def test_kickoff_refresh_skips_ros_ranks_and_waits_for_a_running_refresh(session, seeded, monkeypatch):
    seen = []
    monkeypatch.setattr(yahoo_experts, "refresh", lambda *args, **kw: seen.append(kw) or 1)
    assert weekly_refresh.KICKOFF_SOURCES[yahoo_experts.SOURCE](session, None, SEASON, WEEK) == 1
    assert seen == [{"include_ros": False}]
    assert weekly_refresh._refresh_lock.acquire(blocking=False)
    try:
        statuses = weekly_refresh.refresh_before_kickoff(session, SEASON, WEEK, Settings())
    finally:
        weekly_refresh._refresh_lock.release()
    assert {s["state"] for s in statuses.values()} == {"busy"}


def test_kickoff_tick_refreshes_and_rebuilds_only_in_the_hour_before_a_game(engine, seeded, monkeypatch, caplog):
    sunday = Game(WEEK, "CIN", "BAL", None, None, None, None, "2026-10-25", "13:00")   # 17:00 UTC
    monkeypatch.setattr("services.schedule_strength.load_schedule", lambda session, season: Schedule(games=(sunday,)))
    monkeypatch.setattr("services.projections.latest_season", lambda session: SEASON)
    monkeypatch.setattr("config.get_settings", lambda: Settings(weekly_auto_refresh=True))
    built = []
    monkeypatch.setattr("services.weekly_rankings.build_weekly_rankings", lambda session, league, week: built.append(week))
    refreshed = []

    def factory():
        return Session(engine)

    def refresh(session, season, week):
        refreshed.append((season, week))
        return {"espn": {"state": "updated"}}

    early = datetime(2026, 10, 25, 15, 30, tzinfo=timezone.utc)
    assert auto_update.kickoff_tick(factory, early, refresh) is None and refreshed == []
    soon = early + timedelta(minutes=45)                      # 45 minutes before kickoff
    assert auto_update.kickoff_tick(factory, soon, refresh) == {"espn": {"state": "updated"}}
    assert refreshed == [(SEASON, WEEK)] and built == [WEEK]
    with caplog.at_level("WARNING", logger="services.auto_update"):          # a source that didn't refresh is logged
        auto_update.kickoff_tick(factory, soon, lambda session, season, week: {"espn": {"state": "error"},
                                                                               "sleeper": {"state": "fresh"}})
    assert "espn not refreshed" in caplog.text and built == [WEEK, WEEK]
    monkeypatch.setattr("config.get_settings", lambda: Settings(weekly_auto_refresh=False))
    assert auto_update.kickoff_tick(factory, soon, refresh) is None and len(refreshed) == 1
