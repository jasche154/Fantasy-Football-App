"""Your imported Yahoo teams: roster and lineup, league-aware waivers and trades."""
import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from api.deps import DbId, Position
from api.integration_routes import HTTP_TIMEOUT_SECONDS, YAHOO_ERRORS, _yahoo_http_error
from api.weekly_routes import flags_for
from config import get_settings
from database.db import get_session
from database.models import Player
from services import my_team as mt
from services import serialize, yahoo_sync
from services.valuation import NoDataError, build_valuation

router = APIRouter(prefix="/api/my-team")


def _league_or_404(session: Session, league_id: int) -> tuple:
    try:
        return mt.find_league(session, league_id)
    except mt.LeagueNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


def _league_summary(league, team) -> dict:
    rules = mt.league_rules(league)
    return {"id": league.id, "key": league.platform_league_id, "name": league.name, "season": league.season,
            "team": team.name, "scoring": rules.get("scoring", "ppr"), "teams": rules.get("num_teams"),
            "starters": rules.get("starters"), "week": rules.get("week")}


def _plain_ref(player_id: int, player: Player | None) -> dict:
    return {"id": player_id, "name": player.full_name if player else f"Player {player_id}",
            "position": player.position if player else None, "team": player.nfl_team if player else None}


@router.get("/leagues")
def leagues(session: Session = Depends(get_session)) -> dict:
    return {"leagues": [_league_summary(league, team) for league, team in mt.my_leagues(session)]}


@router.get("/{league_id}")
def my_team(league_id: DbId, session: Session = Depends(get_session)) -> dict:
    _league_or_404(session, league_id)
    try:
        team = mt.build_my_team(session, league_id)
    except NoDataError as exc:
        raise HTTPException(503, str(exc)) from exc
    by_id = team.weekly()
    flags = flags_for(team.rankings, team.valuation)
    # Rostered players with no stats this season (a rookie yet to play) still need a name.
    unknown = {s.player_id for s in team.spots if s.player_id not in team.valuation.by_id}
    people = {p.id: p for p in session.scalars(select(Player).where(Player.id.in_(unknown)))} if unknown else {}
    best_ids = {pid for ids in team.best.values() for pid in ids}
    roster = []
    for spot in team.spots:
        value = team.valuation.by_id.get(spot.player_id)
        weekly = by_id.get(spot.player_id)
        roster.append({
            "slot": spot.slot, "starting": spot.starting, "in_best_lineup": spot.player_id in best_ids,
            "player": serialize.player_ref(value) if value else _plain_ref(spot.player_id, people.get(spot.player_id)),
            "week": serialize.weekly_player(weekly, flags.get(spot.player_id, ())) if weekly else None,
            "ros_ppg": value.ros_ppg if value else None, "trade_value": value.trade_value if value else None,
            "pos_rank": value.pos_rank if value else None,
            "locked": spot.player_id in team.locked,
            "kickoff": team.kickoff[spot.player_id].isoformat() if spot.player_id in team.kickoff else None,
        })
    starting_ids = [s.player_id for s in team.spots if s.starting]
    return {
        "league": _league_summary(team.league, team.team), "week": team.rankings.week,
        "roster": roster,
        "alerts": team.alerts,
        "lineup": {
            "current_total": mt.lineup_total(starting_ids, by_id),
            "best_total": mt.lineup_total([pid for ids in team.best.values() for pid in ids], by_id),
            "changes": [{"start": serialize.player_ref(c.start), "start_projection": c.start.projection,
                         "bench": serialize.player_ref(team.valuation.by_id[c.bench_id])
                         if c.bench_id in team.valuation.by_id else None,
                         "bench_projection": c.bench_projection if c.bench_id is not None else None,
                         "slot": c.slot, "gain": c.gain, "confidence": c.confidence} for c in team.changes],
        },
    }


@router.get("/{league_id}/briefing")
def briefing(league_id: DbId, session: Session = Depends(get_session)) -> dict:
    """This week's briefing (lineup, matchup, waivers, trade, alerts): the stored one while its data stamp is
    current, else a template-only one built now. Never calls the LLM; the headline is made in the background."""
    from services import briefing as br

    _league_or_404(session, league_id)
    try:
        return br.current(session, league_id)
    except NoDataError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/{league_id}/waivers")
def waivers(league_id: DbId, position: Position | None = None, limit: int = Query(25, ge=1, le=30),
            session: Session = Depends(get_session)) -> dict:
    """Free agents in your league scored by how much they add to your lineup (with the player to drop),
    and what to do for your league's waiver type: a FAAB bid, a priority claim or wait, or add now."""
    from services.league_moves import waiver_plan

    _league_or_404(session, league_id)
    try:
        plan = waiver_plan(session, league_id, position, limit)
    except NoDataError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"league": plan["league"].name, "season": plan["rankings"].season, "week": plan["rankings"].week,
            "league_type": plan["league_type"], "weeks_left": plan["weeks_left"],
            "my_priority": plan["my_priority"], "my_balance": plan["my_balance"], "faab_budget": plan["faab_budget"],
            "trade_end_date": plan["trade_end_date"],
            "results": [{**serialize.waiver(c), "lineup_gain": gain,
                         "drop": serialize.player_ref(drop) if drop else None, "advice": advice.as_dict()}
                        for gain, c, drop, advice in plan["rows"]]}


@router.get("/{league_id}/trades")
def trades(league_id: DbId, want_position: Position | None = None, session: Session = Depends(get_session)) -> dict:
    league, _ = _league_or_404(session, league_id)
    from services.league_trades import deadline_passed, lineup_effect, lineup_label, score_trades

    rules = mt.league_rules(league)
    body = {"league": league.name, "perspective": "give = from your roster, get = from their roster",
            "trade_end_date": rules.get("trade_end_date"), "deadline_passed": False,
            "note": "your_gain / their_gain: points each starting lineup gains over the rest of the season"}
    if deadline_passed(rules.get("trade_end_date")):
        return {**body, "deadline_passed": True, "teams": []}
    league, by_team = mt.league_trades(session, league_id, want_position)
    weeks = build_valuation(session, mt.league_settings(league)).weeks_remaining
    return {**body, "teams": [
                {"team": r.team.name, "owner": r.team.owner_display_name, "needs": list(r.needs),
                 "offers": [{**serialize.trade_offer(o, weeks), "your_gain": mine, "their_gain": theirs,
                             "helps_both": lineup_effect(mine) == lineup_effect(theirs) == "helps",
                             "lineup_label": lineup_label(mine, theirs),
                             "fills_their_need": [p.position for p in o.give if p.position in r.needs]}
                            for o, mine, theirs in offers]}
                for r, offers in score_trades(session, league_id, by_team)]}


@router.post("/{league_id}/sync")
def sync(league_id: DbId, session: Session = Depends(get_session)) -> dict:
    """Re-import this league's rosters and rules from Yahoo."""
    league, _ = _league_or_404(session, league_id)
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as http:
            return yahoo_sync.import_league(session, get_settings(), http, league.platform_league_id)
    except YAHOO_ERRORS as exc:
        raise _yahoo_http_error(exc) from exc


@router.get("/{league_id}/matchup")
def matchup(league_id: DbId, session: Session = Depends(get_session)) -> dict:
    """This week's opponent, both lineups, win probability, and the upside / safe / expected lineups."""
    from services.matchup import build_matchup

    _league_or_404(session, league_id)
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as http:
            return build_matchup(session, get_settings(), http, league_id)
    except YAHOO_ERRORS as exc:
        raise _yahoo_http_error(exc) from exc


@router.get("/{league_id}/playoffs")
def playoffs(league_id: DbId, session: Session = Depends(get_session)) -> dict:
    """Each player's fantasy-playoff weeks (opponent, schedule factor, bye, projection) and the best lineup per week."""
    from services.playoffs import playoff_outlook

    _league_or_404(session, league_id)
    return playoff_outlook(session, league_id)


@router.get("/{league_id}/league")
def league_overview(league_id: DbId, session: Session = Depends(get_session)) -> dict:
    """Power rankings with simulated playoff odds, and each manager's trading and waiver tendencies."""
    from services import league_insights

    _league_or_404(session, league_id)
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as http:
            return league_insights.build(session, get_settings(), http, league_id)
    except YAHOO_ERRORS as exc:
        raise _yahoo_http_error(exc) from exc


@router.get("/{league_id}/news")
def roster_news(league_id: DbId, limit: int = Query(15, ge=1, le=40), session: Session = Depends(get_session)) -> dict:
    """The newest news across your roster (Sleeper's partners), newest first, plus each player's
    latest item time (`latest`) so the app can flag players with news you haven't opened."""
    from integrations.sleeper_news import news_by_player

    league, mine = _league_or_404(session, league_id)
    ids = [s.player_id for s in mt.rosters(session, league).get(mine.id, [])]
    with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as http:
        by_player = news_by_player(session, ids, http)
    items = sorted((i for news in by_player.values() for i in news), key=lambda i: i["published"] or "", reverse=True)
    return {"items": items[:limit], "source": "Sleeper",
            "latest": {str(pid): news[0]["published"] for pid, news in by_player.items() if news[0]["published"]}}


@router.get("/{league_id}/streaming")
def streaming(league_id: DbId, session: Session = Depends(get_session)) -> dict:
    """Defense (and one-QB-league quarterback) streaming grid for the next three weeks, with a suggested path."""
    from services.streaming import streaming_grid

    _league_or_404(session, league_id)
    try:
        return streaming_grid(session, league_id)
    except NoDataError as exc:
        raise HTTPException(503, str(exc)) from exc
