"""Replay League: the import steps dynasty and keeper leagues need (services/replay_data.prepare_season runs them).

- "dynasty_adp" (`load_dynasty_adp`): FantasyFootballCalculator's dynasty startup list and rookie-draft list
  (adp_history.FFC_DYNASTY) into replay_adp under formats "dynasty" and "rookie", exactly as FFC publishes them:
  no MyFantasyLeague tail and no player borrowed from another list (the rookie list holds rookies only, the
  dynasty list only what dynasty drafters took). Matched by name (FFC has no ids; SeasonMatcher), defenses by
  team. A list FFC answers without data is remembered per season (replay_data.ADP_NO_DATA_KEY, beside the draft
  lists) and not asked for again until a forced run; any other failure is retried next run. A list stored by an older
  matcher (replay_data.MATCHER_KEY below adp_history.MATCHER_VERSION) is fetched once more outside a request. FFC's own
  lists are thin (2021's startup list names 142 players, 2025's 85; a player its mock drafts took too rarely is left
  out: Kyle Pitts in 2021, Puka Nacua in 2025), so a gap is FFC's, not the matcher's (replay_dynasty.board places
  such a player). Optional: a season
  without them is still playable (a dynasty league prices on the redraft list).
- "draft_picks" (`load_draft_picks`): nflverse's draft picks for every class from FIRST_DRAFT to the season, into
  the shared cache services/sim_draft_picks reads (downloaded only when a class is not settled in it), so
  replay_pool can tell each player's experience (replay_dynasty_lists) without a download. Optional too.

A dynasty league cannot wait for someone to prepare its season again (a season prepared before these steps existed
still reads as ready), so `ensure` runs the three steps a dynasty league reads (these two and replay_birth_dates'),
each skipping what it already has: when a dynasty league is created or rolls to its next season (api/replay_routes,
api/replay_season_routes) and for every dynasty league's real season in auto_update's background check. Its
callers hold replay_data.exclusive(); a season build (replay_pool) never downloads. Best-effort: a failure is logged
by type and retried next time, and the league goes on with what is there (a league with no experience at all is
refused by its route). ENABLED is the tests' off switch (tests/conftest.py): no test reaches the network through it.

Errors carry exception type names only.
"""
import logging
import time

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from database.models import NflGame, ReplayAdp
from integrations import adp_history
from integrations.adp_history import AdpEntry, HistoryClient, HistoryError, SeasonMatcher
from services import replay_birth_dates, replay_data, replay_state as rs, sim_draft_picks
from services.replay_adp_format import DYNASTY_LISTS

log = logging.getLogger(__name__)

FIRST_DRAFT = 2000             # the oldest draft class a 2018 player came from (Tom Brady's): hand-set, a range bound
ENABLED = True                 # `ensure`'s downloads; tests/conftest.py turns them off for every test
RETRY_SECONDS = 600.0          # inside a request an nflverse download just made, or just failed, is not made again
_tried: dict[tuple[int, str], float] = {}      # (season, step) -> time.monotonic() of the last try in this process
QUICK_TIMEOUT_SECONDS = 10.0   # a list download inside a request (`ensure(quick=True)`); FFC answers in under a second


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


def load_dynasty_adp(session: Session, season: int, client: HistoryClient, force: bool = False,
                     refresh: bool = True) -> dict:
    """The "dynasty_adp" step (module docstring): {format: {rows, matched, unmatched}} per list fetched. `refresh`:
    also fetch again a stored list matched by an older adp_history.MATCHER_VERSION (once: the version is recorded
    when a run ends without a failed download); off inside a request (`ensure(quick=True)`), which only fills gaps."""
    stored = set(session.scalars(select(ReplayAdp.format).distinct().where(
        ReplayAdp.season == season, ReplayAdp.format.in_(DYNASTY_LISTS))))
    remembered = replay_data._no_ffc_data(session, season)
    no_data = set() if force else remembered & set(DYNASTY_LISTS)
    behind = replay_data.matched_with(session, season) < adp_history.MATCHER_VERSION
    stale = refresh and behind
    wanted = [fmt for fmt in DYNASTY_LISTS if force or fmt not in (set() if stale else stored) | no_data]
    if not wanted:
        if stale:
            replay_data.record_matcher(session, season)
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
    # every stored list now matched by this version (a list that failed with nothing stored is a gap, retried anyway)
    if behind and (not stored or ((stale or force) and not out["errors"])):
        replay_data.record_matcher(session, season)
    return out


def load_draft_picks(season: int) -> dict:
    """The "draft_picks" step (module docstring); never raises."""
    try:
        picks = sim_draft_picks.draft_picks(range(FIRST_DRAFT, season + 1))
    except Exception as exc:                            # nflreadpy raises a mix of HTTP and parsing errors
        log.warning("draft picks %s: failed (%s)", season, type(exc).__name__)
        return {"errors": {"draft_picks": type(exc).__name__}}
    return {"picks": sum(p["season"] == season for p in picks), "classes": len({p["season"] for p in picks})}


def ensure(session: Session, season: int, client: HistoryClient | None = None, quick: bool = False) -> dict:
    """What a dynasty league on the real `season` reads, loaded where missing (module docstring): {step: result},
    failures under "errors" by type. The caller holds replay_data.exclusive(). `quick`: inside a request, where the
    user and both import locks wait: one short try per list (auto_update's pass retries at leisure)."""
    if not ENABLED:
        return {"skipped": "downloads off"}
    out: dict = {"errors": {}}
    patience = {"timeout": QUICK_TIMEOUT_SECONDS, "attempts": 1} if quick else {}
    http = client or HistoryClient(pause=adp_history.PAUSE_SECONDS, **patience)
    try:
        out["dynasty_adp"] = load_dynasty_adp(session, season, http, refresh=not quick)
        out["errors"].update(out["dynasty_adp"].pop("errors", {}))
    except Exception as exc:                            # best-effort: the league goes on without the lists
        session.rollback()
        log.warning("dynasty lists %s: failed (%s)", season, type(exc).__name__)
        out["errors"]["dynasty_adp"] = type(exc).__name__
    finally:
        if client is None:
            http.close()
    today = sim_draft_picks._today()
    settled = today.year if today.month >= sim_draft_picks.SETTLED_MONTH else today.year - 1
    # every class a download can settle today, so the league's next seasons find theirs in the cache
    for step, work in (("draft_picks", lambda: load_draft_picks(max(season, settled))),
                       ("birth_dates", lambda: replay_birth_dates.load_birth_dates(season))):
        if quick and time.monotonic() - _tried.get((season, step), -RETRY_SECONDS) < RETRY_SECONDS:
            out[step] = {"skipped": "tried a moment ago"}
            continue
        _tried[(season, step)] = time.monotonic()
        try:
            result = work()
        except Exception as exc:                        # a cache that can't be written: by type, the rest goes on
            log.warning("%s %s: failed (%s)", step, season, type(exc).__name__)
            out["errors"][step] = type(exc).__name__
            continue
        out["errors"].update(result.pop("errors", {}))
        out[step] = result
    return out


def league_seasons(session: Session) -> list[int]:
    """The real seasons dynasty leagues are on now (a simulated league's season is frozen in its save)."""
    seasons = set()
    for row in rs.list_leagues(session):
        try:
            settings = rs.settings_from_json(row.settings)
        except (TypeError, ValueError) as exc:          # a league that can't be read is its own route's 500
            log.warning("replay league %s: unreadable settings (%s)", row.id, type(exc).__name__)
            continue
        if settings.mode == "dynasty" and settings.sim_from is None:
            seasons.add(settings.season)
    return sorted(seasons)
