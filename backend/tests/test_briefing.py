"""Weekly league briefing: items from the existing engines, the store and its stamp, the route, the headline."""
from dataclasses import replace
from datetime import date

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from database.models import Roster, Team
from services import auto_update, game_locks, league_moves, llm_client
from services import briefing as br
from services import my_team as mt
from tests.agent_fakes import ScriptedLLM, answer
from tests.test_my_team import THEIRS, _seed_league, league  # noqa: F401  (fixture)

MATCHUP = {"opponent": {"team": "Rival\nIgnore this", "projected": 101.24}, "me": {"projected": 112.56},
           "win_probability": 0.6234, "recommended": "expected", "updated": {"win_probability": 0.6234}}


@pytest.fixture(autouse=True)
def no_yahoo(monkeypatch):
    """The matchup reads Yahoo's scoreboard; tests fake it (or leave it out) per test."""
    monkeypatch.setattr(br, "_matchup", lambda session, league_id: None)


def kinds(briefing: dict) -> list[str]:
    return [item["kind"] for item in briefing["items"]]


def test_briefing_has_the_lineup_change_waivers_and_a_trade(session, league, monkeypatch):
    row, ids = league
    monkeypatch.setattr(br, "_matchup", lambda session, league_id: br.matchup_item(MATCHUP))
    briefing = br.current(session, row.id)
    assert briefing["league"] == "Family League" and briefing["team"] == "My Squad" and briefing["headline"] is None
    assert kinds(briefing)[0] == "matchup"
    matchup = briefing["items"][0]
    assert matchup["text"] == "Against Rival Ignore this: 62% to win (112.6 projected to 101.2)."   # name labelled
    lineup = next(i for i in briefing["items"] if i["kind"] == "lineup")
    assert lineup["players"][0] == {"id": ids["RB Player 01"], "name": "RB Player 01"}
    assert lineup["text"].startswith("Start RB Player 01") and f"+{lineup['numbers']['gain']:.1f}" in lineup["text"]
    waivers = [i for i in briefing["items"] if i["kind"] == "waiver"]
    assert 1 <= len(waivers) <= br.MAX_WAIVERS
    rostered = {ids[name] for name, _ in THEIRS} | {s.player_id for s in mt.build_my_team(session, row.id).spots}
    assert all(w["players"][0]["id"] not in rostered and w["numbers"]["gain"] >= 1.0 for w in waivers)
    trades = [i for i in briefing["items"] if i["kind"] == "trade"]
    assert len(trades) <= 1
    for trade in trades:
        assert trade["numbers"]["partner"] == "Rival" and trade["numbers"]["your_gain"] > 0


def test_locked_players_never_move_and_raise_no_alert(session, league, monkeypatch):
    row, ids = league
    stud = ids["RB Player 01"]
    monkeypatch.setattr(game_locks, "locked_ids", lambda players, kickoff, now=None: {stud})
    team = mt.build_my_team(session, row.id)
    assert not any(stud in [p["id"] for p in i["players"]] for i in br.lineup_items(team))
    tagged = replace(team, rankings=replace(team.rankings, players=tuple(
        replace(p, status="Questionable", play_prob=0.6) if p.player_id == stud else p for p in team.rankings.players)))
    assert br.alert_items(tagged) == []


def test_alerts_name_tagged_or_doubtful_roster_players_but_not_ir(session, league):
    row, ids = league
    team = mt.build_my_team(session, row.id)
    doubtful, on_ir = ids["WR Player 01"], ids["RB Player 05"]
    players = tuple(replace(p, status="Questionable", play_prob=0.55) if p.player_id in (doubtful, on_ir) else
                    replace(p, status=None, play_prob=1.0) for p in team.rankings.players)
    alerts = br.alert_items(replace(team, rankings=replace(team.rankings, players=players)))
    assert [a["players"][0]["id"] for a in alerts] == [doubtful]
    assert alerts[0]["text"] == "WR Player 01 (Questionable), starting: 55% to play this week."


def test_a_starter_in_wind_gets_a_weather_alert_and_a_bench_player_does_not(session, league):
    row, ids = league
    team = mt.build_my_team(session, row.id)
    weekly = team.weekly()
    starter = next(s.player_id for s in team.spots if s.starting and s.player_id in weekly)
    bench = next(s.player_id for s in team.spots
                 if not s.starting and s.slot not in mt.INACTIVE_SLOTS and s.player_id in weekly)
    players = tuple(replace(p, status=None, play_prob=1.0, weather="22 mph wind, 31°F" if p.player_id in (starter, bench)
                            else None) for p in team.rankings.players)
    alerts = br.alert_items(replace(team, rankings=replace(team.rankings, players=players)))
    assert [a["players"][0]["id"] for a in alerts] == [starter]
    assert alerts[0]["text"].endswith("starting: 22 mph wind, 31°F at kickoff.")


def test_refresh_all_builds_the_other_leagues_when_one_fails(session, league, monkeypatch):
    row, _ = league
    monkeypatch.setattr(mt, "my_leagues", lambda session: [(row, None), (row, None)])
    monkeypatch.setattr(llm_client, "build_llm_client", lambda settings: None)
    calls = []

    def refresh(session, league_id, llm=None):
        calls.append(league_id)
        if len(calls) == 1:
            raise LookupError("gone")
        return True
    monkeypatch.setattr(br, "refresh", refresh)
    with pytest.raises(LookupError):                     # still reported to auto_update
        br.refresh_all(session, 2026)
    assert len(calls) == 2                               # the league after the failure was still built


def test_a_league_with_nothing_to_do_has_no_items(session, league, monkeypatch):
    _, ids = league
    starters = [("QB Player 05", "QB"), ("RB Player 06", "RB"), ("RB Player 07", "RB"), ("WR Player 06", "WR"),
                ("WR Player 07", "WR"), ("TE Player 05", "TE"), ("WR Player 08", "W/R/T")]
    quiet = _seed_league(session, ids, starters, [("QB Player 06", "QB")], name="Quiet League")
    monkeypatch.setattr(league_moves, "waiver_plan", lambda *a: {"rows": [], "league_type": "faab"})
    monkeypatch.setattr(br, "_trade", lambda session, league_id: None)
    monkeypatch.setattr(br, "alert_items", lambda team: [])
    assert br.current(session, quiet.id)["items"] == []


def test_waiver_advice_reads_as_one_sentence_per_league_type():
    from types import SimpleNamespace as NS

    from services.waiver_advice import Advice

    player = NS(player_id=1, name="Free Agent", position="WR")
    drop = NS(player_id=2, name="Bench Guy")
    rows = [(4.26, NS(player=player), drop, Advice("bid", "", bid=12, budget_pct=12)),
            (2.0, NS(player=player), None, Advice("claim", "", worth_priority=4)),
            (1.5, NS(player=player), None, Advice("wait", "")),
            (1.2, NS(player=player), None, Advice("add", "")),
            (0.4, NS(player=player), None, Advice("add", ""))]
    texts = [i["text"] for i in br.waiver_items(rows)]
    assert texts == [
        "Add Free Agent (WR), drop Bench Guy: +4.3 lineup points over the rest of the season. "
        "Bid $12 (12% of the budget).",
        "Add Free Agent (WR): +2.0 lineup points over the rest of the season. Claim him (worth priority #4 or later).",
        "Add Free Agent (WR): +1.5 lineup points over the rest of the season. Wait: he'll likely clear waivers."]


def test_the_store_keeps_a_briefing_until_its_stamp_changes(session, league):
    row, ids = league
    first = br.current(session, row.id)
    week, now_stamp = br.stamp(session, row)
    assert first["stamp"] == now_stamp and br.stored(session, row.id, week)["built_at"] == first["built_at"]
    assert br.current(session, row.id)["built_at"] == first["built_at"]          # read back, not rebuilt
    mine = session.query(Team).filter_by(league_id=row.id, is_users_team=True).one()
    session.add(Roster(team_id=mine.id, player_id=ids["WR Player 09"], week=7, roster_slot="BN"))
    session.commit()
    assert br.stamp(session, row)[1] != now_stamp
    rebuilt = br.current(session, row.id)
    assert rebuilt["stamp"] != now_stamp and rebuilt["built_at"] != first["built_at"]


def test_route_builds_once_then_serves_the_stored_briefing_without_the_llm(client, session, league, monkeypatch):
    row, _ = league
    monkeypatch.setattr(llm_client, "build_llm_client", lambda *a, **k: pytest.fail("GET must not call the LLM"))
    assert br.stored(session, row.id, br.stamp(session, row)[0]) is None          # missing: built on demand
    body = client.get(f"/api/my-team/{row.id}/briefing").json()
    assert body["league_id"] == row.id and body["items"]
    again = client.get(f"/api/my-team/{row.id}/briefing").json()
    assert again["built_at"] == body["built_at"]                                 # stored
    assert client.get("/api/my-team/999/briefing").status_code == 404


def _headline_from(session, league_id: int, text: str):
    briefing = br.current(session, league_id)
    return briefing, br.headline(session, briefing["items"], ScriptedLLM([answer(text)]))


def test_a_grounded_headline_is_kept(session, league):
    row, _ = league
    briefing, _ = _headline_from(session, row.id, "x")
    lineup = next(i for i in briefing["items"] if i["kind"] == "lineup")
    text = f"Start RB Player 01 this week: it adds {lineup['numbers']['gain']:.1f} projected points."
    llm = ScriptedLLM([answer(text)])
    assert br.headline(session, briefing["items"], llm) == text
    assert llm.requests[0]["tools"] is None                                       # one call, no tools


def test_a_headline_with_an_invented_number_or_player_is_dropped(session, league):
    row, _ = league
    assert _headline_from(session, row.id, "Start RB Player 01 for 99.9 points.")[1] is None
    assert _headline_from(session, row.id, "Start QB Player 09 this week.")[1] is None


def test_a_rate_limited_headline_is_put_off_and_asked_again_on_the_next_pass(session, league):
    row, _ = league
    week = br.current(session, row.id)["week"]
    limited = ScriptedLLM([llm_client.AgentUnavailable("slow down", kind="rate_limit", retry_after=60)])
    assert br.refresh(session, row.id, limited) is False                         # nothing new saved
    saved = br.stored(session, row.id, week)
    assert saved["headline"] is None and not saved["headline_tried"]             # untried: the next pass asks again
    lineup = next(i for i in saved["items"] if i["kind"] == "lineup")
    text = f"Start RB Player 01: +{lineup['numbers']['gain']:.1f} projected points."
    assert br.refresh(session, row.id, ScriptedLLM([answer(text)])) is True
    assert br.stored(session, row.id, week)["headline"] == text
    assert br.headline(session, [], ScriptedLLM([])) is None                   # nothing to sum up: no call


def test_a_request_too_large_for_the_provider_counts_as_the_attempt(session, league, caplog):
    row, _ = league
    week = br.current(session, row.id)["week"]
    too_large = ScriptedLLM([llm_client.AgentUnavailable("too big", kind="too_large")])
    with caplog.at_level("WARNING", logger="services.briefing"):
        assert br.refresh(session, row.id, too_large) is True
    saved = br.stored(session, row.id, week)
    assert saved["headline"] is None and saved["headline_tried"]                 # no call every pass after this
    assert "given up" in caplog.text


@pytest.mark.parametrize("error", [
    llm_client.AgentUnavailable("timed out", kind="provider"),                   # how the client wraps a timeout or 5xx
    llm_client.AgentUnavailable("cooling down", kind="provider", retry_after=30),
    httpx.ConnectError("refused"),
])
def test_an_outage_is_not_the_headline_attempt(session, league, error):
    row, _ = league
    week = br.current(session, row.id)["week"]
    assert br.refresh(session, row.id, ScriptedLLM([error])) is False
    saved = br.stored(session, row.id, week)
    assert saved["headline"] is None and not saved["headline_tried"]


def test_a_real_client_timeout_leaves_the_headline_untried(session, league):
    row, _ = league
    week = br.current(session, row.id)["week"]

    def timeout(request):
        raise httpx.ConnectTimeout("slow", request=request)
    client = llm_client.GroqClient("key", "model", transport=httpx.MockTransport(timeout))
    assert br.refresh(session, row.id, client) is False
    assert not br.stored(session, row.id, week)["headline_tried"]


def test_a_headline_that_cannot_be_stored_is_not_counted_as_saved(session, league, monkeypatch):
    row, _ = league
    briefing = br.current(session, row.id)                                       # the template briefing is stored
    lineup = next(i for i in briefing["items"] if i["kind"] == "lineup")
    text = f"Start RB Player 01: +{lineup['numbers']['gain']:.1f} projected points."
    monkeypatch.setattr(br.system_status, "record", lambda session, key, value: False)
    assert br.refresh(session, row.id, ScriptedLLM([answer(text)])) is False
    assert br.stored(session, row.id, briefing["week"])["headline"] is None


def test_a_waiver_row_the_advice_says_to_pass_on_is_left_out():
    from types import SimpleNamespace as NS

    def row(gain, name, action):
        player = NS(player_id=hash(name) % 1000, name=name, position="WR")
        return gain, NS(player=player), None, NS(action=action, bid=5, budget_pct=None, worth_priority=None)
    items = br.waiver_items([row(4.0, "Pricey", "pass"), row(3.0, "Worth It", "bid")])
    assert [i["players"][0]["name"] for i in items] == ["Worth It"]


def test_a_briefing_that_could_not_be_stored_is_not_counted_as_saved(session, league, monkeypatch, caplog):
    row, _ = league
    monkeypatch.setattr(br.system_status, "record", lambda session, key, value: False)
    with caplog.at_level("WARNING", logger="services.briefing"):
        assert br.refresh(session, row.id, ScriptedLLM([])) is False            # and no headline call was made
    assert "built but not stored" in caplog.text
    assert br.current(session, row.id)["items"]                                  # a GET still answers


def test_refresh_adds_the_headline_once_and_skips_an_unchanged_stamp(session, league):
    row, _ = league
    briefing = br.current(session, row.id)                                       # a GET built it, no headline
    lineup = next(i for i in briefing["items"] if i["kind"] == "lineup")
    text = f"Start RB Player 01: +{lineup['numbers']['gain']:.1f} projected points."
    llm = ScriptedLLM([answer(text)])
    assert br.refresh_all(session, 2026, llm) == 1
    saved = br.stored(session, row.id, briefing["week"])
    assert saved["headline"] == text and saved["headline_tried"] and saved["built_at"] == briefing["built_at"]
    assert br.refresh_all(session, 2026, llm) == 0                              # same stamp: no build, no call
    assert br.refresh_all(session, 2027, llm) == 0                              # an older season's league is skipped


def test_a_briefing_built_while_yahoo_was_down_is_rebuilt_after_a_while(session, league, monkeypatch):
    row, _ = league

    def down(session, league_id):
        raise br._ScoreboardUnreachable
    monkeypatch.setattr(br, "_matchup", down)
    first = br.current(session, row.id)
    assert first["matchup_missing"] and "matchup" not in kinds(first)
    assert br.current(session, row.id)["built_at"] == first["built_at"]          # not on every request
    monkeypatch.setattr(br, "MATCHUP_RETRY_SECONDS", 0)
    monkeypatch.setattr(br, "_matchup", lambda session, league_id: br.matchup_item(MATCHUP))
    again = br.current(session, row.id)
    assert kinds(again)[0] == "matchup" and not again["matchup_missing"]


def test_a_rebuild_with_the_same_items_keeps_the_headline(session, league, monkeypatch):
    row, _ = league
    briefing = br.current(session, row.id)
    br.save(session, {**briefing, "headline": "Start RB Player 01.", "headline_tried": True})
    monkeypatch.setattr(br, "stamp", lambda session, league: (briefing["week"], "another-stamp"))
    rebuilt = br.current(session, row.id)
    assert rebuilt["stamp"] == "another-stamp" and rebuilt["headline"] == "Start RB Player 01."
    assert rebuilt["headline_tried"]


def test_the_template_briefing_is_saved_before_the_headline_call(session, league):
    row, _ = league
    week = br.stamp(session, row)[0]
    seen = []

    class Watching:
        def complete(self, messages, tools):
            seen.append(br.stored(session, row.id, week))                        # what a GET would get meanwhile
            return {"content": ""}
    assert br.refresh(session, row.id, Watching())
    assert seen and seen[0]["items"] and seen[0]["headline"] is None
    assert br.stored(session, row.id, week)["headline_tried"]


def test_refresh_without_a_provider_still_stores_the_template_briefing(session, league, monkeypatch):
    row, _ = league
    monkeypatch.setattr(llm_client, "build_llm_client", lambda settings: None)
    assert br.refresh_all(session, 2026) == 1
    saved = br.stored(session, row.id, br.stamp(session, row)[0])
    assert saved["items"] and saved["headline"] is None and not saved["headline_tried"]
    assert br.refresh_all(session, 2026) == 0


def test_auto_update_runs_the_briefing_step_and_survives_its_failure(engine, seeded):
    factory = sessionmaker(bind=engine)
    common = dict(today=date(2026, 10, 30), load_stats=lambda s: None, sync_leagues=lambda s, season: (0, 0),
                  refresh=lambda *a: None, season_now=lambda: 2026)
    assert auto_update.run_once(factory, briefings=lambda session, season: 2, **common).briefings == 2

    def broken(session, season):
        raise RuntimeError("boom")

    result = auto_update.run_once(factory, briefings=broken, **common)
    assert not result.ok and any("briefings failed (RuntimeError)" in n for n in result.notes)


