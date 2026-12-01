"""Replay League: the import steps dynasty and keeper leagues need (services/replay_data.prepare_season runs them).

- "dynasty_adp" (`load_dynasty_adp`): FantasyFootballCalculator's dynasty startup list and rookie-draft list
  (adp_history.FFC_DYNASTY) into replay_adp under formats "dynasty" and "rookie", exactly as FFC publishes them:
  no MyFantasyLeague tail and no player borrowed from another list (the rookie list holds rookies only, the
  dynasty list only what dynasty drafters took). Matched by name (FFC has no ids; SeasonMatcher), defenses by
  team. A list FFC answers without data is remembered per season (replay_data.ADP_NO_DATA_KEY, beside the draft
  lists) and not asked for again until a forced run; any other failure is retried next run. Optional: a season
  without them is still playable (a dynasty league prices on the redraft list).
- "draft_picks" (`load_draft_picks`): nflverse's draft picks for every class from FIRST_DRAFT to the season, into
  the shared cache services/sim_draft_picks reads (downloaded only when a class is not settled in it), so
  replay_pool can tell each player's experience (replay_dynasty_lists) without a download. Optional too.

Errors carry exception type names only.
"""
import logging

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from database.models import NflGame, ReplayAdp
from integrations import adp_history
from integrations.adp_history import AdpEntry, HistoryClient, HistoryError, SeasonMatcher
from services import replay_data, sim_draft_picks
from services.replay_adp_format import DYNASTY_LISTS

log = logging.getLogger(__name__)

FIRST_DRAFT = 2000             # the oldest draft class a 2018 player came from (Tom Brady's): hand-set, a range bound


def _store(session: Session, season: int, fmt: str, pairs: list[tuple[AdpEntry, int | None]]) -> int:
    """Replace the season's `fmt` list with FFC's matched rows (a player listed twice keeps his first pick)."""
    rows, seen = [], set()
    for entry, pid in pairs:
        if pid is not None and pid not in seen:
            seen.add(pid)
            rows.append({"season": season, "player_id": pid, "format": fmt, "adp": entry.adp, "stdev": entry.stdev,
                         "source": adp_history.FFC, "team": entry.team})
    if not rows:                                        # never shrink a stored list to nothing
        raise HistoryError(f"FFC's {season} {fmt} list matched none of its {len(pairs)} players.")
    session.execute(delete(ReplayAdp).where(ReplayAdp.season == season, ReplayAdp.format == fmt))
    session.execute(insert(ReplayAdp), rows)
    session.commit()
    return len(rows)


def kickoff(session: Session, season: int) -> str | None:
    """The date of the season's first game (None without a schedule): a list drafted past it is in-season data.
    A live season is only prepared after its week 1, when FFC's current-year window already covers played games."""
    return session.scalar(select(func.min(NflGame.gameday)).where(NflGame.season == season, NflGame.week == 1))


def load_dynasty_adp(session: Session, season: int, client: HistoryClient, force: bool = False) -> dict:
    """The "dynasty_adp" step (module docstring): {format: {rows, matched, unmatched}} per list fetched."""
    stored = set(session.scalars(select(ReplayAdp.format).distinct().where(
        ReplayAdp.season == season, ReplayAdp.format.in_(DYNASTY_LISTS))))
    remembered = replay_data._no_ffc_data(session, season)
    no_data = set() if force else remembered & set(DYNASTY_LISTS)
    wanted = [fmt for fmt in DYNASTY_LISTS if force or fmt not in stored | no_data]
    if not wanted:
        return {"skipped": True, "stored": sorted(stored), "no_data": sorted(no_data)}
    out: dict = {"errors": {}}
    missing: set[str] = set()
    matcher = SeasonMatcher(session, season)
    began = kickoff(session, season)
    for fmt in wanted:
        try:
            entries = adp_history.fetch_ffc(client, season, fmt, began)
            pairs = [(e, replay_data.adp_player(matcher, e, {}, {})) for e in entries]
            rows = _store(session, season, fmt, pairs)
        except HistoryError as exc:
            session.rollback()
            if isinstance(exc, adp_history.FfcNoDataError):
                missing.add(fmt)
            else:
                out["errors"][f"adp ffc {fmt}"] = type(exc).__name__
            log.warning("ADP %s: no %s list from FFC (%s)", season, fmt, type(exc).__name__)
            continue
        unmatched = [f"{e.name} ({e.position}, {e.adp})" for e, pid in pairs if pid is None]
        out[fmt] = {"rows": rows, "matched": f"{len(pairs) - len(unmatched)}/{len(pairs)}",
                    "unmatched": unmatched[:replay_data.UNMATCHED_SHOWN]}
        if unmatched:
            log.info("ADP %s %s: %d unmatched: %s", season, fmt, len(unmatched), "; ".join(unmatched))
    known = (replay_data._no_ffc_data(session, season) - set(wanted)) | missing    # merged: load_adp writes there too
    if known != replay_data._no_ffc_data(session, season):
        replay_data._record_no_ffc_data(session, season, known)
    if missing:
        out["no_data"] = sorted(missing)
    return out


def load_draft_picks(season: int) -> dict:
    """The "draft_picks" step (module docstring); never raises."""
    try:
        picks = sim_draft_picks.draft_picks(range(FIRST_DRAFT, season + 1))
    except Exception as exc:                            # nflreadpy raises a mix of HTTP and parsing errors
        log.warning("draft picks %s: failed (%s)", season, type(exc).__name__)
        return {"errors": {"draft_picks": type(exc).__name__}}
    return {"picks": sum(p["season"] == season for p in picks), "classes": len({p["season"] for p in picks})}
