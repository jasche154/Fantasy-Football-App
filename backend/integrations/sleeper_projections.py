"""Sleeper's weekly projections (RotoWire numbers): past seasons for Replay League, this week for Week X.

An undocumented endpoint of Sleeper's public API. It returns a row for every player it knows (about
3,300), most of them placeholders without points; only rows projected above zero are kept. Sleeper scores
PPR, half-PPR and standard itself, kickers and defenses included. A row's nested `player` object is
today's metadata (current team), so only the name and position are read from it.

Week X (`refresh`) stores this week's projected raw stats in weekly_source_projections (source "sleeper"),
like ESPN, so they are scored with each league's settings; the row's own `team` is this week's team.
"""
from typing import Any

import httpx
from sqlalchemy.orm import Session

from integrations.adp_history import HistoryClient, HistoryError, parse_rows
from integrations.espn_history import WeekProjection
from integrations.weekly_sources import USER_AGENT, PlayerMatcher, SourceError, normalize_team, replace_snapshot, source_row
from services.league import POSITIONS as WEEKLY_POSITIONS

SOURCE = "sleeper"
URL = "https://api.sleeper.app/projections/nfl/{season}/{week}"
POSITIONS = ("QB", "RB", "WR", "TE", "K", "DEF")
SAME_IN_EVERY_FORMAT = ("K", "DST")


def fetch_week(http: HistoryClient, season: int, week: int) -> list:
    params = [("season_type", "regular"), *(("position[]", p) for p in POSITIONS), ("order_by", "pts_ppr")]
    payload = http.get_json("Sleeper projections", URL.format(season=season, week=week), params=params)
    if not isinstance(payload, list):
        raise HistoryError("Sleeper projections returned an unexpected response.")
    return payload


def _points(stats: dict, key: str) -> float | None:
    value = stats.get(key)
    return round(float(value), 2) if isinstance(value, (int, float)) else None


def _projection(row: dict) -> WeekProjection | None:
    stats, player = row.get("stats") or {}, row.get("player") or {}
    ppr, source_id = _points(stats, "pts_ppr"), row.get("player_id")
    if not ppr or ppr <= 0 or not source_id:
        return None
    position = str(player.get("position") or "").upper()
    position = "DST" if position == "DEF" else position
    std = _points(stats, "pts_std")
    half = _points(stats, "pts_half_ppr")
    if position in SAME_IN_EVERY_FORMAT:
        std = half = ppr
    if std is None and half is not None:
        std = round(2 * half - ppr, 2)                  # half-PPR is the midpoint of the two
    if std is None:
        return None                                     # no standard number: guessing PPR would overstate it
    half = round((ppr + std) / 2, 2) if half is None else half
    name = f"{player.get('first_name') or ''} {player.get('last_name') or ''}".strip()
    team = normalize_team(str(source_id)) if position == "DST" else None      # a defense's id is its team code
    return WeekProjection(str(source_id), name, position, ppr, half, std, team=team)


def parse_week(payload: Any) -> list[WeekProjection]:
    """Every player Sleeper projected above zero for the week."""
    return parse_rows("Sleeper projections", payload if isinstance(payload, list) else [], _projection)


def week_projections(http: HistoryClient, season: int, week: int) -> list[WeekProjection]:
    return parse_week(fetch_week(http, season, week))


# Sleeper stat keys -> this app's projected-stat keys (services.weekly_model.points_from_stats).
STAT_KEYS = {"pass_yd": "pass_yds", "pass_td": "pass_tds", "pass_int": "ints", "rush_yd": "rush_yds",
             "rush_td": "rush_tds", "rec": "rec", "rec_yd": "rec_yds", "rec_td": "rec_tds", "fum_lost": "fumbles_lost"}
TWO_POINT_KEYS = ("pass_2pt", "rush_2pt", "rec_2pt")


def _weekly_stats(stats: dict) -> dict[str, float] | None:
    """The row's projected stat line in this app's keys, or None (no positive projection)."""
    if not isinstance(stats.get("pts_ppr"), (int, float)) or stats["pts_ppr"] <= 0:
        return None
    number = lambda key: float(stats[key]) if isinstance(stats.get(key), (int, float)) else 0.0  # noqa: E731
    line = {ours: number(theirs) for theirs, ours in STAT_KEYS.items() if number(theirs)}
    line["two_pt"] = sum(number(key) for key in TWO_POINT_KEYS)
    return line if any(line.values()) else None


def weekly_rows(payload: list, season: int, week: int, matcher: PlayerMatcher) -> list[dict]:
    """weekly_source_projections rows for every QB/RB/WR/TE Sleeper projects above zero."""
    rows = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        player = item.get("player") or {}
        position = str(player.get("position") or "").upper()
        name = f"{player.get('first_name') or ''} {player.get('last_name') or ''}".strip()
        stats = _weekly_stats(item.get("stats") or {}) if position in WEEKLY_POSITIONS and name else None
        if stats is None:
            continue
        team = item.get("team") or player.get("team")
        player_id = matcher.match(name, team, position, sleeper_id=str(item.get("player_id") or "") or None)
        rows.append(source_row(season, week, SOURCE, player_id=player_id, name=name, position=position,
                               team=team, opponent=item.get("opponent"), stats=stats))
    return rows


def refresh(session: Session, http: httpx.Client, season: int, week: int) -> int:
    """One request: this week's QB/RB/WR/TE projections, replacing the stored snapshot."""
    params = [("season_type", "regular"), *(("position[]", p) for p in WEEKLY_POSITIONS), ("order_by", "pts_ppr")]
    try:
        response = http.get(URL.format(season=season, week=week), params=params, headers={"User-Agent": USER_AGENT})
    except httpx.HTTPError as exc:
        raise SourceError(f"Sleeper projections request failed ({type(exc).__name__}).") from exc
    if response.status_code >= 400:
        raise SourceError(f"Sleeper projections returned HTTP {response.status_code}.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise SourceError("Sleeper projections returned a non-JSON response.") from exc
    if not isinstance(payload, list):
        raise SourceError("Sleeper projections returned an unexpected response.")
    return replace_snapshot(session, season, week, SOURCE, weekly_rows(payload, season, week, PlayerMatcher(session)))
