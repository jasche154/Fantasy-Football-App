"""Replay League: the preseason facts a dynasty or keeper league reads, as replay_pool builds a season.

- `lists`: the season's dynasty startup ADP and rookie-draft ADP (replay_adp formats "dynasty" and "rookie",
  imported by services/replay_dynasty_data.py), for the pool's players; empty when the season has none.
- `experience`: player -> NFL seasons before this one (0 = a rookie). A drafted player counts from his draft
  (nflverse draft picks, read from the sim_draft_picks cache only: replay_data's prepare downloads it, a build
  never does; no cache = no drafted players known); an undrafted one from the first stored rookie list that
  names him (a season after this one does not count). Never from this season's games or stats: who plays is the
  future at the draft. A player found by neither is a veteran or unknown (left out).
"""
from collections.abc import Collection

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from database.models import Player, ReplayAdp
from services.replay_adp_format import DYNASTY, ROOKIE
from services.sim_draft_picks import cached_draft_seasons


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
    drafted = cached_draft_seasons()
    gsis = dict(session.execute(select(Player.id, Player.gsis_id).where(Player.gsis_id.is_not(None))).all())
    first_rookie_list = dict(session.execute(
        select(ReplayAdp.player_id, func.min(ReplayAdp.season)).where(
            ReplayAdp.format == ROOKIE, ReplayAdp.season <= season).group_by(ReplayAdp.player_id)).all())
    found: dict[int, int] = {}
    for pid in players:
        start = drafted.get(gsis.get(pid, ""), first_rookie_list.get(pid))
        if start is not None and start <= season:
            found[pid] = season - start
    return found
