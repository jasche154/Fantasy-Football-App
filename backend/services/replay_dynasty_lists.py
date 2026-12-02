"""Replay League: the preseason facts a dynasty or keeper league reads, as replay_pool builds a season.

- `lists`: the season's dynasty startup ADP and rookie-draft ADP (replay_adp formats "dynasty" and "rookie",
  imported by services/replay_dynasty_data.py), for the pool's players; empty when the season has none.
- `experience`: player -> NFL seasons before this one (0 = a rookie). A drafted player counts from his draft
  (nflverse draft picks, read from the sim_draft_picks cache only: replay_data's prepare downloads it, a build
  never does; no cache = no drafted players known); an undrafted one from his nflverse rookie season (the birth
  dates cache, replay_birth_dates: Austin Ekeler, Adam Thielen had none before), else the first stored rookie list
  that names him (a season after this one does not count). Never from this season's games or stats: who plays is the
  future at the draft. A player found by neither is a veteran or unknown (left out).
- `ages`: player -> whole years on September 1 of the season, from his nflverse birth date
  (services/replay_birth_dates.py's cache, read only), else his age at the NFL draft (the draft picks cache) plus
  the seasons since; neither = unknown (left out).
- `rookie_picks`: a player in his first two seasons -> (his place on his rookie season's rookie list (a drafted rookie
  the list leaves out: the place his NFL pick and position usually get, replay_rookie_order.place, as in the rookie
  draft), else on his class's NFL draft order among RB / WR / TE, his games before this season): the draft capital a
  dynasty league's floor reads (replay_dynasty_value).
- `stand_ins`: a rookie drafted in the NFL this year -> (the rookie-list place his NFL pick and position usually get,
  services/replay_rookie_order.py; his pick): where the rookie draft puts one without a rookie-list place.
"""
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from database.models import Player, PlayerStatsWeekly, ReplayAdp
from services import replay_birth_dates, replay_rookie_order
from services.projections import REGULAR_SEASON
from services.replay_adp_format import DYNASTY, ROOKIE
from services.sim_draft_picks import cached_draft_ages, cached_draft_order, cached_draft_seasons

if TYPE_CHECKING:
    from services.replay_pool import PoolPlayer

# A simulated rookie's age on September 1 when the offseason file gives none: the median age of the players drafted
# at his position in the 2018-2025 NFL drafts (nflverse picks with nflverse birth dates; QB 94 players, RB 168,
# WR 258, TE 116, K 17). Measured once and kept here: the simulated future season is built without the network.
ROOKIE_AGE = {"QB": 23, "RB": 22, "WR": 22, "TE": 22, "K": 23}
# A class with no rookie list is placed by NFL draft pick among these positions only: with QBs in (the NFL drafts them
# far earlier than 1-QB dynasty rookie drafts do) the dynasty chart's QB Spearman fell from 0.582 to 0.575, under the
# one-season chart's 0.576 (replay_chart_eval --dynasty, 2018-2023); without them TE rose 0.548 -> 0.562.
STAND_IN_POSITIONS = ("RB", "WR", "TE")


def lists(session: Session, season: int, players: Collection[int]) -> tuple[dict[int, float], dict[int, float]]:
    """({player: dynasty startup ADP}, {player: rookie-draft ADP}) of `season`, for `players`."""
    found: dict[str, dict[int, float]] = {DYNASTY: {}, ROOKIE: {}}
    for pid, fmt, adp in session.execute(select(ReplayAdp.player_id, ReplayAdp.format, ReplayAdp.adp).where(
            ReplayAdp.season == season, ReplayAdp.format.in_((DYNASTY, ROOKIE)))):
        if pid in players:
            found[fmt][pid] = adp
    return found[DYNASTY], found[ROOKIE]


def experience(session: Session, season: int, players: Collection[int]) -> dict[int, int]:
    """{player: seasons before `season`} for `players` (module docstring)."""
    drafted, entered = cached_draft_seasons(), replay_birth_dates.cached_rookie_seasons()
    gsis = dict(session.execute(select(Player.id, Player.gsis_id).where(Player.gsis_id.is_not(None))).all())
    first_rookie_list = dict(session.execute(
        select(ReplayAdp.player_id, func.min(ReplayAdp.season)).where(
            ReplayAdp.format == ROOKIE, ReplayAdp.season <= season).group_by(ReplayAdp.player_id)).all())
    found: dict[int, int] = {}
    for pid in players:
        code = gsis.get(pid, "")
        known = [year for year in (entered.get(code), first_rookie_list.get(pid)) if year is not None]
        start = drafted.get(code, min(known, default=None))       # undrafted: the earlier of the two sources
        if start is not None and start <= season:
            found[pid] = season - start
    return found


def ages(session: Session, season: int, players: Collection[int]) -> dict[int, int]:
    """{player: age on September 1 of `season`} for `players` (module docstring)."""
    births, drafted = replay_birth_dates.cached_birth_dates(), cached_draft_ages()
    gsis = dict(session.execute(select(Player.id, Player.gsis_id).where(Player.gsis_id.is_not(None))).all())
    found: dict[int, int] = {}
    for pid in players:
        code = gsis.get(pid, "")
        if code in births:
            found[pid] = replay_birth_dates.age_on(births[code], season)
        elif code in drafted and drafted[code][0] <= season:
            draft_season, draft_age = drafted[code]
            # nflverse's draft age is the September 1 age already: equal for 6,401 of 6,608 players with a birth date
            found[pid] = draft_age + season - draft_season
    return found


def rookie_picks(session: Session, season: int, experience: Mapping[int, int]) -> dict[int, tuple[float, int]]:
    """{player in his first two seasons: (his place on his rookie season's rookie-draft list, his NFL regular-season
    games before `season`)}: the draft capital a dynasty league's value floor reads (replay_dynasty_value). A drafted
    rookie a class's list leaves out takes `_usual_places` (Garrett Wilson, the 10th pick, is not on FFC's 2022 list:
    without it he had no floor at all). A class with no rookie list (FFC has none for 2024 or the live season) is placed by NFL draft pick among its backs,
    receivers and tight ends (the draft picks cache; STAND_IN_POSITIONS); a player neither names has none."""
    young = {pid: season - n for pid, n in experience.items() if n in (0, 1)}
    places: dict[int, dict[int, float]] = {}
    for first in set(young.values()):
        listed = session.execute(select(ReplayAdp.player_id, ReplayAdp.adp).where(
            ReplayAdp.season == first, ReplayAdp.format == ROOKIE)).all()
        ranked = sorted(listed or _by_nfl_pick(session, first), key=lambda r: (r[1], r[0]))
        places[first] = {pid: float(n) for n, (pid, _) in enumerate(ranked, 1)}
        if listed:      # a drafted rookie the list leaves out (FFC's are thin): the place his NFL pick usually gets
            left_out = [pid for pid, start in young.items() if start == first and pid not in places[first]]
            places[first].update(_usual_places(session, first, left_out))
    last_year = [pid for pid, first in young.items() if first < season]
    games = dict(session.execute(select(PlayerStatsWeekly.player_id, func.count()).where(
        PlayerStatsWeekly.season == season - 1, PlayerStatsWeekly.season_type == REGULAR_SEASON,
        PlayerStatsWeekly.player_id.in_(last_year)).group_by(PlayerStatsWeekly.player_id)).all()) if last_year else {}
    return {pid: (places[first][pid], games.get(pid, 0)) for pid, first in young.items() if pid in places[first]}


def _usual_places(session: Session, season: int, players: Collection[int]) -> dict[int, float]:
    """{drafted player of `season`'s class: replay_rookie_order.place of his position and NFL overall pick}."""
    order = cached_draft_order(season)
    rows = session.execute(select(Player.id, Player.gsis_id, Player.position).where(
        Player.id.in_(list(players)))).all() if order and players else []
    found = {pid: replay_rookie_order.place(position, order[gsis]) for pid, gsis, position in rows if gsis in order}
    return {pid: round(place, 2) for pid, place in found.items() if place is not None}


def _by_nfl_pick(session: Session, season: int) -> list[tuple[int, float]]:
    """[(player, NFL overall pick)] of `season`'s drafted STAND_IN_POSITIONS players: a rookie list's stand-in."""
    order = cached_draft_order(season)
    rows = session.execute(select(Player.id, Player.gsis_id).where(
        Player.gsis_id.in_(list(order)), Player.position.in_(STAND_IN_POSITIONS))).all() if order else []
    return [(pid, float(order[gsis])) for pid, gsis in rows]


def stand_ins(session: Session, season: int, experience: Mapping[int, int],
              players: Mapping[int, "PoolPlayer"]) -> dict[int, tuple[float, int]]:
    """{rookie (`experience` 0) in `season`'s NFL draft class: (replay_rookie_order.place of his position and overall
    pick, that pick)} from the draft picks cache; a position with no fitted curve, or an undrafted rookie, has none."""
    order = cached_draft_order(season)
    rookies = [pid for pid, years in experience.items() if years == 0]
    if not order or not rookies:
        return {}
    gsis = dict(session.execute(select(Player.id, Player.gsis_id).where(Player.id.in_(rookies))).all())
    found = {}
    for pid in rookies:
        pick = order.get(gsis.get(pid) or "")
        where = replay_rookie_order.place(players[pid].position, pick) if pick is not None else None
        if where is not None:
            found[pid] = (round(where, 2), pick)
    return found
