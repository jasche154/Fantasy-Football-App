"""Agent waiver/trade tools on a real imported roster: league-aware evaluate_trade (lineup gain on both
sides, balance players only from the two rosters), structured waiver rows, and power-ranking market fields."""
import json

import pytest

from database.models import Roster, Team
from services import league_insights, league_trades
from tests.test_my_team import MINE, RULES, THEIRS, league  # noqa: F401  (fixture)
from tools.definitions import TOOLS
from tools.shaping import fit
from tools.registry import ToolError

MINE_NAMES = {name for name, _ in MINE}
THEIR_NAMES = {name for name, _ in THEIRS}


def test_league_trade_scores_both_lineups(session, league):
    row, ids = league
    result = TOOLS.call(session, "evaluate_trade", {"give": ["WR Player 05"], "get": ["WR Player 02"]})
    assert result["league"] == "Family League" and result["partner"] == "Rival"
    assert isinstance(result["your_lineup_gain"], float) and isinstance(result["their_lineup_gain"], float)
    assert isinstance(result["acceptable_to_them"], bool)

    # Same scorer as the trade calculator, so both show the same gains.
    calculator = league_trades.trade_impact(session, row.id, [ids["WR Player 05"]], [ids["WR Player 02"]])
    assert result["your_lineup_gain"] == calculator["your_gain"]
    assert result["their_lineup_gain"] == calculator["their_gain"]


def test_league_trade_names_the_partners_needs(session, league):
    from services import my_team as mt
    from services.valuation import build_valuation

    row, _ = league
    settings = mt.league_settings(row)
    rival = session.query(Team).filter_by(league_id=row.id, name="Rival").one()
    needs = mt.team_needs(build_valuation(session, settings), settings, mt.rosters(session, row)).get(rival.id)
    assert needs                                      # two teams: the weaker one needs every position it trails at
    result = TOOLS.call(session, "evaluate_trade", {"give": ["WR Player 05"], "get": ["WR Player 02"]})
    assert result["their_needs"] == list(needs)


def test_league_balance_players_come_from_the_two_rosters_only(session, league):
    sides = set()
    for give, get in ((["QB Player 01"], ["RB Player 03"]), (["RB Player 01"], ["QB Player 02"]),
                      (["TE Player 01"], ["QB Player 02"])):
        result = TOOLS.call(session, "evaluate_trade", {"give": give, "get": get})
        for suggestion in result["balance_suggestions"]:
            sides.add(suggestion["add_to"])
            name = suggestion["player"]["name"]
            assert name in (THEIR_NAMES if suggestion["add_to"] == "get" else MINE_NAMES)   # ask them / add yours
            assert name not in give + get
    assert sides == {"get", "give"}                               # both directions exercised


def test_league_trade_errors_and_partial_cases(session, league):
    row, ids = league
    with pytest.raises(ToolError, match="already on your roster"):
        TOOLS.call(session, "evaluate_trade", {"give": ["WR Player 05"], "get": ["RB Player 01"]})
    third = Team(league_id=row.id, platform_team_id="third", name="Third", owner_display_name="T", is_users_team=False)
    session.add(third)
    session.flush()
    session.add(Roster(team_id=third.id, player_id=ids["QB Player 03"], week=7, roster_slot="QB"))
    session.commit()
    not_mine = TOOLS.call(session, "evaluate_trade", {"give": ["WR Player 04"], "get": ["WR Player 02"]})
    assert "your_lineup_gain" not in not_mine and "isn't on your roster" in not_mine["lineup_note"]
    free_agent = TOOLS.call(session, "evaluate_trade", {"give": ["WR Player 05"], "get": ["WR Player 04"]})
    assert "your_lineup_gain" not in free_agent and "partner" not in free_agent
    assert "aren't on a team" in free_agent["lineup_note"]


def test_waiver_rows_are_structured_and_fit_the_budget(session, league):
    result = TOOLS.call(session, "get_league_waivers", {"limit": 10})
    assert result["league_type"] == "free_agency" and result["weeks_left"] >= 1
    assert len(json.dumps(result)) <= 6000
    for r in result["results"]:
        assert r["action"] in {"add", "wait"} and r["lineup_gain"] > 0
        assert r["drop"]["reason"]
        if "player" in r["drop"]:
            assert r["drop"]["player"].split(" (")[0] in MINE_NAMES and "ros_ppg" in r["drop"]


def test_faab_league_rows_carry_bid_market_and_worth(session, league):
    row, _ = league
    row.scoring_settings = json.dumps({**RULES, "uses_faab": True, "faab_budget": 100})
    session.commit()
    result = TOOLS.call(session, "get_league_waivers", {"limit": 10})        # no Yahoo: estimated market
    assert result["league_type"] == "faab" and result["faab_budget"] == 100
    assert result["results"] and len(json.dumps(result)) <= 6000
    for r in result["results"]:
        assert r["action"] in {"bid", "pass"} and r["estimate"] is True
        assert isinstance(r["market"], int) and isinstance(r["worth"], int)
        assert (r["action"] == "bid") == ("bid" in r)


def test_power_rankings_show_balances_priority_and_habits(session, league, monkeypatch):
    team = {"power_rank": 1, "team": "Rival", "is_users_team": False, "record": "5-2", "points_for": 800.0,
            "strength": 110.0, "playoff_odds": 0.8, "expected_wins": 9.1, "faab_balance": 42, "waiver_priority": 3,
            "tendencies": {"label": "Active trader", "trades": 3, "trades_for": ["RB"], "trades_away": ["WR"],
                           "picks_up": ["TE"]}}
    monkeypatch.setattr(league_insights, "build", lambda *a, **k: {"league": "Family League", "playoff_teams": 6,
                                                                   "teams": [team]})
    row = TOOLS.call(session, "get_power_rankings", {})["teams"][0]
    assert (row["faab_balance"], row["waiver_priority"]) == (42, 3)
    assert (row["trades_away"], row["picks_up"], row["trades_for"]) == (["WR"], ["TE"], ["RB"])


def test_players_from_different_teams_become_one_trade_per_team(session, league):
    """'Trade X for Bijan or Walker': the model may send both as `get`; each team gets its own evaluation."""
    row, ids = league
    third = Team(league_id=row.id, platform_team_id="third", name="Third", owner_display_name="T", is_users_team=False)
    session.add(third)
    session.flush()
    session.add(Roster(team_id=third.id, player_id=ids["QB Player 03"], week=7, roster_slot="QB"))
    session.commit()
    result = TOOLS.call(session, "evaluate_trade", {"give": ["WR Player 05"], "get": ["WR Player 02", "QB Player 03"]})
    assert "different teams" in result["note"]
    partners = [trade["partner"] for trade in result["trades"]]
    assert partners == ["Rival", "Third"]
    for trade, name in zip(result["trades"], ["WR Player 02", "QB Player 03"]):
        assert [p["player"]["name"] for p in trade["get"]["players"]] == [name] and "your_lineup_gain" in trade
    single = TOOLS.call(session, "evaluate_trade", {"give": ["WR Player 05"], "get": ["WR Player 02"]})
    assert result["trades"][0]["your_lineup_gain"] == single["your_lineup_gain"]
    assert "give" in result and all("give" not in t and "balance_suggestions" not in t for t in result["trades"])
    # Half of Groq's round budget (two calls in one round) still shows every alternative.
    trimmed = json.loads(fit(result, 3_000, TOOLS.get("evaluate_trade").trim_keys))
    assert [t["partner"] for t in trimmed["trades"]] == ["Rival", "Third"]


def test_a_player_already_on_your_roster_in_get_is_still_a_clear_error(session, league):
    with pytest.raises(ToolError, match="already on your roster"):
        TOOLS.call(session, "evaluate_trade", {"give": ["WR Player 05"], "get": ["WR Player 02", "RB Player 01"]})




def test_a_free_agent_named_with_a_rostered_player_is_its_own_trade(session, league):
    result = TOOLS.call(session, "evaluate_trade", {"give": ["WR Player 05"], "get": ["WR Player 02", "WR Player 04"]})
    first, free_agent = result["trades"]
    assert first["partner"] == "Rival" and "aren't on a team" in free_agent["lineup_note"]


def test_an_empty_trade_list_says_why(session, league, monkeypatch):
    from services import league_moves

    full = TOOLS.call(session, "find_league_trades", {})
    assert full["teams"] and "no_offers" not in full
    monkeypatch.setattr(league_moves, "score_trades", lambda *_args: [])
    result = TOOLS.call(session, "find_league_trades", {"want_position": "RB"})
    assert result["teams"] == [] and "evaluate_trade" in result["no_offers"]


def test_league_trades_follow_the_deadline_and_explain_their_gains(session, league):  # noqa: F811
    from services import my_team as mt

    offers = [o for team in TOOLS.call(session, "find_league_trades", {})["teams"] for o in team["offers"]]
    assert offers and all("accept_chance" in o for o in offers)
    row, _ = league
    row.scoring_settings = json.dumps({**mt.league_rules(row), "trade_end_date": "2000-01-01"})
    session.commit()
    closed = TOOLS.call(session, "find_league_trades", {})
    assert closed["deadline_passed"] is True and closed["teams"] == [] and "deadline" in closed["note"]
