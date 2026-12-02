"""Replay League: one-time import of a past season's point-in-time data.

    python -m services.replay_data --seasons 2018-2025 [--force]

prepare_season makes one season playable, skipping whatever is already stored (unless forced):
1. game results from nflverse: weekly player stats, schedule, kicker games and team game stats, then
   ("snaps") its snap counts into the shared player_snap_counts_weekly (optional: a failure never blocks);
2. the 32 team-defense pseudo-players;
3. preseason ADP (Fantasy Football Calculator, then MyFantasyLeague for the players it lacks) into replay_adp,
   one list per draft format (ppr, half, std, 2qb; the league's settings pick one, services/replay_adp_format),
   then ("experts") FantasyPros position ranks into replay_expert_ranks (services/replay_experts.py; 2020 on;
   optional: a failure never blocks), then ("dynasty_adp") FFC's dynasty startup and rookie-draft lists and
   ("draft_picks") nflverse's draft picks into their cache (services/replay_dynasty_data.py; both optional), and
   ("birth_dates") nflverse's birth dates into theirs (services/replay_birth_dates.py: dynasty ages; optional);
4. ESPN's and Sleeper's pre-game projections for every regular-season week into replay_projections;
5. each week's injury tags (official report and roster status, nflverse) into replay_injuries
   (services/replay_injuries.py), matched after the ADP step because it creates drafted players who never played.

Outside requests go through one polite client (a pause between requests, one retry). Problems are
reported as exception type names only. Whether a season is ready to play is services/replay_pool's call.
"""
import argparse
import json
import logging
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager

import httpx
from sqlalchemy import delete, func, insert, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from database.models import (
    KickerGame, NflGame, Player, PlayerSnapCountsWeekly, PlayerStatsWeekly, ReplayAdp, ReplayProjection,
    TeamGameStats,
)
from integrations import adp_history, espn_history, sleeper_projections
from integrations.adp_history import PAUSE_SECONDS, AdpEntry, HistoryClient, HistoryError, SeasonMatcher, name_key
from integrations.espn_history import WeekProjection
from integrations.weekly_sources import normalize_team
from services import replay_adp_format, replay_birth_dates, replay_experts, replay_live, replay_pool, replay_superflex, system_status
from services.replay_experts import load_expert_ranks
from services.replay_injuries import load_injuries

log = logging.getLogger(__name__)

STATUS_KEY = "replay_prepare"
ADP_NO_DATA_KEY = "replay_adp_no_data"          # {season: [ADP formats FFC answered without a list]}
MATCHER_KEY = "replay_adp_matcher"              # {season: adp_history.MATCHER_VERSION its dynasty lists were matched by}
LIVE_KEY = "replay_live_prepared"               # {season prepared in progress: last week its last clean prepare covered}
RESULT_TABLES = {"player_stats_weekly": PlayerStatsWeekly, "nfl_games": NflGame,
                 "kicker_games": KickerGame, "team_game_stats": TeamGameStats}
SOURCES = ((espn_history.SOURCE, espn_history.week_projections),
           (sleeper_projections.SOURCE, sleeper_projections.week_projections))
UNMATCHED_SHOWN = 10
FFC_BORROWED = "ffc_borrowed"                    # a row adp_rows took from another format's FFC list
_prepare_lock = threading.Lock()
FAILED_SHOWN = 3                        # failed downloads named in a refresh's status


class ReplayDataError(RuntimeError):
    """A season's game results could not be loaded, so nothing else can be matched to it."""


def _check_season(season: int, session: Session | None = None) -> int | None:
    """None for a complete season (replay_live.replay_seasons: 2018 through the newest complete one), the last real
    week for the season in progress (replay_live.current_live); ValueError for any other season."""
    seasons = replay_live.SUPPORTED_SEASONS          # complete for good: no database read needed
    if season > seasons[-1] and session is not None:
        seasons = replay_live.replay_seasons(session)
    if season in seasons:
        return None
    live = replay_live.current_live(session) if session is not None and season > seasons[-1] else None
    if live and live[0] == season:
        return live[1]
    raise ValueError(f"Replay seasons run from {seasons[0]} to {seasons[-1]}"
                     f"{f' (and {live[0]}, in progress)' if live else ''}; {season} can't be prepared"
                     f"{'' if live or season < seasons[0] else ' until its week 1 is final'}.")


def _prepared_through(session: Session, season: int) -> int | None:
    """The last week its last clean prepare covered, for a season prepared while in progress (None otherwise)."""
    done = (system_status.read(session, LIVE_KEY) or {}).get(str(season))
    return None if done is None else int(done)


def table_counts(session: Session, season: int) -> dict[str, int]:
    return {name: session.scalar(select(func.count()).select_from(model).where(model.season == season)) or 0
            for name, model in RESULT_TABLES.items()}


def rename_game_teams(session: Session, season: int) -> int:
    """nflverse schedules keep old codes (OAK, SD, STL) while its stats use today's; store today's."""
    renamed = 0
    for game in session.scalars(select(NflGame).where(NflGame.season == season)):
        teams = (normalize_team(game.home_team), normalize_team(game.away_team))
        if teams != (game.home_team, game.away_team):
            game.home_team, game.away_team = teams
            renamed += 1
    session.commit()
    return renamed


def _missing_scores(session: Session, season: int) -> int:
    """Team games without the opponent's score: they were loaded before the schedule's codes were fixed."""
    return session.scalar(select(func.count()).select_from(TeamGameStats).where(
        TeamGameStats.season == season, TeamGameStats.points_against.is_(None))) or 0


def load_game_results(session: Session, season: int, force: bool = False) -> dict:
    """Step 1. Only the loaders replay needs: no depth charts (they crash before 2025), NGS or snaps."""
    from database import advanced_stats, populate_stats as ps

    before = table_counts(session, season)
    index = ps.PlayerIndex(session)
    loaded = []
    if force or not before["player_stats_weekly"]:
        # Creates players the first time they appear (retired ones included). Their current team is left
        # alone on purpose: populate_stats.apply_latest_teams would set it to this old season's team.
        ps.load_feed(session, next(f for f in ps.FEEDS if f.model is PlayerStatsWeekly), [season], index)
        loaded.append("player_stats_weekly")
    errors: dict[str, str] = {}
    try:
        ps.sync_crosswalk(session, index)               # ESPN and Sleeper ids, retried on every prepare
    except Exception as exc:                            # prepare_season holds back ADP and projections
        log.warning("crosswalk: sync failed (%s)", type(exc).__name__)
        session.rollback()
        errors["crosswalk"] = type(exc).__name__
    if force or not before["nfl_games"]:
        ps.load_schedules(session, [season])
        loaded.append("nfl_games")
    renamed = rename_game_teams(session, season)
    if force or not (before["kicker_games"] and before["team_game_stats"]) or _missing_scores(session, season):
        advanced_stats.load_advanced_stats(session, [season], index)    # also creates the kickers
        loaded.append("kicker_games, team_game_stats")
    if loaded and season >= ps.FIRST_SEASON:            # older seasons feed no live model: keep its caches
        ps.record_load(session, [season])               # cached valuations notice the new rows
    counts = table_counts(session, season)
    missing = [name for name, rows in counts.items() if not rows]
    if missing:
        raise ReplayDataError(f"nflverse data for {season} is missing: {', '.join(missing)}.")
    return {**counts, "loaded": loaded, "games_renamed": renamed,
            "team_games_without_score": _missing_scores(session, season), "errors": errors}


def load_snaps(session: Session, season: int, force: bool = False) -> dict:
    """Step 1b. Snap counts (the Players screen's snap %). Every reader of the shared table filters by season
    and seasons before FIRST_SEASON are never read live. Any failure is reported, never raised."""
    from database import populate_stats as ps

    def stored() -> int:
        return session.scalar(select(func.count()).select_from(PlayerSnapCountsWeekly).where(
            PlayerSnapCountsWeekly.season == season)) or 0

    try:
        # A live season's rows belong to the live loader: --force here must not wipe them on a bad download.
        if stored() and (not force or season >= ps.FIRST_SEASON):
            return {"rows": stored(), "skipped": "already loaded"}
        ps.load_snap_counts(session, [season], ps.PlayerIndex(session))     # keeps the old rows if it fails
        rows = stored()
        if rows and season >= ps.FIRST_SEASON:
            ps.record_load(session, [season])
        return {"rows": rows, "errors": {} if rows else {"snaps": "NoRows"}}
    except Exception as exc:                            # optional data: the season stays playable without it
        log.warning("snaps %s: failed (%s)", season, type(exc).__name__)
        session.rollback()
        return {"errors": {"snaps": type(exc).__name__}}


def ensure_defenses(session: Session) -> int:
    """Step 2. Every team's D/ST pseudo-player exists (the live app only creates the rostered ones)."""
    from services.kdst_rankings import TEAM_NAMES, dst_player

    for team in TEAM_NAMES:
        dst_player(session, team)
    session.commit()
    return len(TEAM_NAMES)


def mfl_crosswalk() -> dict[str, str]:
    """MyFantasyLeague id -> gsis id (DynastyProcess, via nflreadpy). HistoryError when it cannot be loaded."""
    import nflreadpy as nfl

    try:
        frame = nfl.load_ff_playerids().select(["mfl_id", "gsis_id"]).drop_nulls()
    except Exception as exc:                            # nflreadpy raises a mix of HTTP and parsing errors
        raise HistoryError(f"The player id crosswalk could not be loaded ({type(exc).__name__}).") from exc
    return {str(int(mfl_id)): gsis for mfl_id, gsis in frame.iter_rows()}


def create_drafted_players(session: Session, entries: Iterable[AdpEntry], crosswalk: dict[str, str]) -> int:
    """Players drafted that summer who never played a loaded season (hurt in camp) still need a row."""
    wanted = {crosswalk[e.mfl_id]: e for e in entries if e.position != "DST" and e.mfl_id in crosswalk}
    known = set(session.scalars(select(Player.gsis_id).where(Player.gsis_id.in_(list(wanted)))))
    new = [Player(gsis_id=gsis, full_name=e.name, position=e.position)
           for gsis, e in wanted.items() if gsis not in known]
    session.add_all(new)
    session.flush()
    return len(new)


def adp_player(matcher: SeasonMatcher, entry: AdpEntry, crosswalk: dict[str, str],
                via_mfl: dict[tuple[str, str], int]) -> int | None:
    if entry.position == "DST":
        return matcher.defense(entry.team)
    return (matcher.by_gsis.get(crosswalk.get(entry.mfl_id or "", ""))
            or matcher.by_espn.get(entry.espn_id or "")
            or via_mfl.get((name_key(entry.name), entry.position))
            or matcher.by_name(entry.name, entry.position))


def adp_rows(season: int, ffc: Sequence[tuple[AdpEntry, int | None]], mfl: Sequence[tuple[AdpEntry, int | None]],
             others: Sequence[Sequence[tuple[AdpEntry, int | None]]] = ()) -> list[dict]:
    """FFC's ADP as published; a player it leaves out but another FFC list of the season has (`others`, the one to
    trust most first) at his ADP and spread there, the same site's 12-team scale (a thin list, like 2026's half-PPR,
    drops top players); then the players in no FFC list, one pick apart after the last pick, in MFL's order (MFL's
    picks are not on FFC's scale: its real drafts include dynasty and keeper leagues).
    Borrowed rows are stored as FFC_BORROWED (never read back as a donor); the 2-QB list's donors come with
    their QBs moved to 2-QB prices (replay_superflex.as_two_qb)."""
    rows: list[dict] = []
    seen: set[int] = set()
    lent = [(pair, FFC_BORROWED) for other in others for pair in other]
    for (entry, player_id), source in (*[(pair, adp_history.FFC) for pair in ffc], *lent):
        if player_id is not None and player_id not in seen:
            seen.add(player_id)
            rows.append({"season": season, "player_id": player_id, "adp": entry.adp, "stdev": entry.stdev,
                         "source": source, "team": entry.team})
    pick = max((row["adp"] for row in rows), default=0.0)
    for entry, player_id in sorted(mfl, key=lambda pair: pair[0].adp):
        if player_id is not None and player_id not in seen:
            seen.add(player_id)
            pick = round(pick + 1.0, 1)
            rows.append({"season": season, "player_id": player_id, "adp": pick, "stdev": None,
                         "source": adp_history.MFL, "team": entry.team})
    return rows


def _donor_formats(adp_format: str) -> list[str]:
    """The FFC lists that fill a player this format's list leaves out: PPR first (FFC's deepest), then the nearest."""
    nearest = replay_adp_format.NEAREST.get(adp_format, replay_adp_format.NEAREST["ppr"])
    return [fmt for fmt in dict.fromkeys(("ppr", *nearest)) if fmt != adp_format]


def _stored_ffc(session: Session, season: int, skip: set[str]) -> dict[str, list[tuple[AdpEntry, int]]]:
    """The season's stored FFC rows (not borrowed ones) of the formats this run does not fetch, as adp_rows' `others`."""
    stored: dict[str, list[tuple[AdpEntry, int]]] = {}
    for row, position in session.execute(select(ReplayAdp, Player.position).join(Player, Player.id == ReplayAdp.player_id)
            .where(ReplayAdp.season == season, ReplayAdp.source == adp_history.FFC, ReplayAdp.format.not_in(skip))
            .order_by(ReplayAdp.adp)):
        entry = AdpEntry(adp_history.FFC, "", position or "", row.adp, row.stdev, row.team)
        stored.setdefault(row.format, []).append((entry, row.player_id))
    return stored


def _ffc_lists(client: HistoryClient, season: int, formats: Iterable[str]
               ) -> tuple[dict[str, list[AdpEntry]], dict[str, str], set[str]]:
    """({format: FFC's list}, errors, formats FFC answered with no list). PPR is required (HistoryError); another
    format FFC cannot give is reported and left out, so whatever is stored for it stays (replay_pool reads the
    nearest format). A failed request is retried next run; an answer without data is not (see load_adp)."""
    lists: dict[str, list[AdpEntry]] = {}
    errors: dict[str, str] = {}
    no_data: set[str] = set()
    for adp_format in formats:
        if adp_format == "ppr":
            lists["ppr"] = adp_history.fetch_ffc(client, season)
            continue
        try:
            lists[adp_format] = adp_history.fetch_ffc(client, season, adp_format)
        except HistoryError as exc:                     # the type says why: FfcNoDataError or a glitch
            errors[f"adp ffc {adp_format}"] = type(exc).__name__
            log.warning("ADP %s: no %s list from FFC (%s)", season, adp_format, type(exc).__name__)
            if isinstance(exc, adp_history.FfcNoDataError):   # FFC said it has none; anything else is retried
                no_data.add(adp_format)
    return lists, errors, no_data


def _no_ffc_data(session: Session, season: int) -> set[str]:
    return set((system_status.read(session, ADP_NO_DATA_KEY) or {}).get(str(season), ()))


def _record_no_ffc_data(session: Session, season: int, formats: set[str]) -> None:
    known = system_status.read(session, ADP_NO_DATA_KEY) or {}
    system_status.record(session, ADP_NO_DATA_KEY, {**known, str(season): sorted(formats)})


def matched_with(session: Session, season: int) -> int:
    """The adp_history.MATCHER_VERSION the season's dynasty lists were last stored with (1: before the marker)."""
    return int((system_status.read(session, MATCHER_KEY) or {}).get(str(season), 1))


def record_matcher(session: Session, season: int) -> None:
    known = system_status.read(session, MATCHER_KEY) or {}
    system_status.record(session, MATCHER_KEY, {**known, str(season): adp_history.MATCHER_VERSION})


def load_adp(session: Session, season: int, client: HistoryClient, force: bool = False) -> dict:
    """Step 3. One list per format in adp_history.FFC_FORMATS (see _ffc_lists), each followed by MFL's tail.
    A format is complete once it has MFL rows; a run fetches only the incomplete ones (all of them when forced),
    and a format FFC answered without a list is remembered (ADP_NO_DATA_KEY) and not asked for again until a
    forced run. If MFL or the id crosswalk fails, every stored format is left exactly as it is (never shrunk) and
    the error reported; a format with nothing stored gets FFC alone for now. The summary's counts are the PPR list's
    (when this run fetched it), plus rows per format.
    A player one format's list leaves out takes his ADP from the season's other FFC lists (adp_rows), fetched now
    or stored. shortcut: MFL's PPR real-draft list fills every format's tail (past FFC's last pick the order barely
    differs); fetch MFL per format (IS_PPR=0, 2-QB leagues) if the tail ever matters."""
    stored = {(fmt, source): rows for fmt, source, rows in session.execute(
        select(ReplayAdp.format, ReplayAdp.source, func.count()).where(ReplayAdp.season == season)
        .group_by(ReplayAdp.format, ReplayAdp.source))}
    ppr_stored = sum(rows for (fmt, _), rows in stored.items() if fmt == "ppr")
    complete = {fmt for fmt, source in stored if source == adp_history.MFL}
    no_data = set() if force else _no_ffc_data(session, season)
    wanted = [fmt for fmt in adp_history.FFC_FORMATS if force or fmt not in complete | no_data]
    if not wanted:
        return {"rows": ppr_stored, "skipped": True}
    lists, errors, missing = _ffc_lists(client, season, wanted)
    if force or missing:
        _record_no_ffc_data(session, season, no_data | missing)
    if not lists:                                       # nothing new from FFC: MFL alone changes nothing
        return {"rows": ppr_stored, "kept": True, "errors": errors}
    mfl: list[AdpEntry] = []
    crosswalk: dict[str, str] = {}
    try:
        mfl = adp_history.fetch_mfl(client, season)
        crosswalk = mfl_crosswalk()
    except HistoryError as exc:                         # MFL rows without ids would be matched by name alone
        errors["adp crosswalk" if mfl else "adp mfl"] = type(exc).__name__
        mfl = []
    if not mfl and stored:                             # keep what is stored; add only formats it lacks, FFC alone
        lists = {fmt: entries for fmt, entries in lists.items() if fmt not in {f for f, _ in stored}}
        if not lists:
            return {"rows": ppr_stored, "kept": True, "errors": errors}
        log.warning("ADP %s: no MFL tail (%s); %s stored from FFC alone, the stored formats kept as they are",
                    season, ", ".join(errors), ", ".join(lists))
    created = create_drafted_players(session, mfl, crosswalk)
    matcher = SeasonMatcher(session, season)
    mfl_pairs = [(e, adp_player(matcher, e, crosswalk, {})) for e in mfl]
    via_mfl = {(name_key(e.name), e.position): pid for e, pid in mfl_pairs if pid is not None}
    pairs = {fmt: [(e, adp_player(matcher, e, crosswalk, via_mfl)) for e in entries] for fmt, entries in lists.items()}
    donors = {**_stored_ffc(session, season, set(pairs)), **pairs}
    lent = {fmt: [replay_superflex.as_two_qb(d, donors[d]) if fmt == replay_adp_format.TWO_QB else donors[d]
                  for d in _donor_formats(fmt) if d in donors] for fmt in pairs}
    by_format = {fmt: adp_rows(season, fmt_pairs, mfl_pairs, lent[fmt]) for fmt, fmt_pairs in pairs.items()}
    session.execute(delete(ReplayAdp).where(ReplayAdp.season == season, ReplayAdp.format.in_(list(by_format))))
    rows = [{**row, "format": fmt} for fmt, fmt_rows in by_format.items() for row in fmt_rows]
    if rows:
        session.execute(insert(ReplayAdp), rows)
    session.commit()
    missed: dict[tuple[str, str], str] = {}             # one line per player, the PPR list's first
    for e, pid in (*(pair for fmt_pairs in pairs.values() for pair in fmt_pairs), *mfl_pairs):
        if pid is None:
            missed.setdefault((e.name, e.position), f"{e.name} ({e.position}, {e.source} {e.adp})")
    absent = sorted(set(adp_history.FFC_FORMATS) - {f for f, _ in stored} - set(by_format))
    if absent:
        log.warning("ADP %s: no list stored for %s (replay_pool reads the nearest format)", season, ", ".join(absent))
    unmatched = list(missed.values())
    if unmatched:
        log.info("ADP %s: %d unmatched: %s", season, len(unmatched), "; ".join(unmatched))
    by_source = Counter(row["source"] for row in by_format.get("ppr", ()))
    positions = dict(session.execute(select(Player.position, func.count()).join(
        ReplayAdp, ReplayAdp.player_id == Player.id).where(ReplayAdp.season == season, ReplayAdp.format == "ppr")
        .group_by(Player.position)).all())
    return {"rows": len(by_format["ppr"]) if "ppr" in by_format else ppr_stored,
            "ffc": by_source[adp_history.FFC], "ffc_borrowed": by_source[FFC_BORROWED], "mfl": by_source[adp_history.MFL],
            "ffc_matched": f"{sum(pid is not None for _, pid in pairs.get('ppr', ()))}/{len(lists.get('ppr', ()))}",
            "mfl_matched": f"{sum(pid is not None for _, pid in mfl_pairs)}/{len(mfl)}",
            "formats": {fmt: len(fmt_rows) for fmt, fmt_rows in by_format.items()},
            "positions": positions, "players_created": created,
            "unmatched": unmatched[:UNMATCHED_SHOWN], "errors": errors}


def projection_rows(matcher: SeasonMatcher, source: str, season: int, week: int,
                    entries: Iterable[WeekProjection]) -> tuple[list[dict], list[WeekProjection]]:
    """(rows to store, entries no player matched). A player a site lists twice keeps the first line."""
    by_id = matcher.by_espn if source == espn_history.SOURCE else matcher.by_sleeper
    rows, unmatched, seen = [], [], set()
    for entry in entries:
        player_id = (matcher.defense(entry.team) if entry.position == "DST"
                     else by_id.get(entry.source_id) or matcher.by_name(entry.name, entry.position))
        if player_id is None:
            unmatched.append(entry)
        elif player_id not in seen:
            seen.add(player_id)
            rows.append({"season": season, "week": week, "player_id": player_id, "source": source,
                         "pts_ppr": entry.pts_ppr, "pts_half": entry.pts_half, "pts_std": entry.pts_std})
    return rows, unmatched


def _store_week(session: Session, season: int, week: int, source: str, rows: list[dict]) -> None:
    session.execute(delete(ReplayProjection).where(
        ReplayProjection.season == season, ReplayProjection.week == week, ReplayProjection.source == source))
    session.execute(insert(ReplayProjection), rows)
    session.commit()


def load_projections(session: Session, season: int, client: HistoryClient, force: bool = False,
                     through: int | None = None) -> dict:
    """Step 4. One request per source and week (weeks 1..through for the season in progress); a source that
    fails is left for the next run."""
    last_week = through or session.scalar(select(func.max(NflGame.week)).where(
        NflGame.season == season, NflGame.game_type == "REG")) or 0
    stored = {(source, week): rows for source, week, rows in session.execute(
        select(ReplayProjection.source, ReplayProjection.week, func.count())
        .where(ReplayProjection.season == season).group_by(ReplayProjection.source, ReplayProjection.week))}
    matcher = SeasonMatcher(session, season)
    out: dict = {"weeks": last_week, "errors": {}}
    for source, fetch in SOURCES:
        rows_by_week: dict[int, int] = {}
        missed: Counter[str] = Counter()
        matched = total = 0
        for week in range(1, last_week + 1):
            if stored.get((source, week)) and not force:
                rows_by_week[week] = stored[(source, week)]
                continue
            try:
                entries = fetch(client, season, week)
            except HistoryError as exc:
                out["errors"][f"projections {source}"] = type(exc).__name__
                break
            if not entries:                             # a changed payload shape parses to nothing: say so
                out["errors"][f"projections {source} week {week}"] = "NoRows"
            rows, unmatched = projection_rows(matcher, source, season, week, entries)
            if rows:                                    # an empty week is not stored, so a re-run asks again
                _store_week(session, season, week, source, rows)
            rows_by_week[week] = len(rows)
            matched, total = matched + len(rows), total + len(entries)
            missed.update({f"{e.name} ({e.position})": e.pts_ppr for e in unmatched})
        out[source] = {"rows": rows_by_week, "matched": f"{matched}/{total}",
                       "unmatched": [name for name, _ in missed.most_common(UNMATCHED_SHOWN)]}
    return out


def prepare_season(session: Session, season: int, http: httpx.Client | None = None, force: bool = False,
                   on_step: Callable[[str], None] | None = None) -> dict:
    """Import everything a replay of `season` needs. Idempotent; returns a summary of each step.

    The season in progress (replay_live) gets weeks 1..through, safe to re-run each week: its game results are
    the live app's (never re-downloaded here), only new weeks' projections are fetched, and its injury tags and
    expert ranks are reloaded whenever the weeks covered have grown since the last clean run, including once it
    is complete (then it is prepared like any past season: every week, the last one included)."""
    through = _check_season(season, session)
    seen_live = season > replay_live.SUPPORTED_SEASONS[-1]        # a season the app saw in progress
    prepared = _prepared_through(session, season) if seen_live else None
    covered = (through or replay_live.progress(session, season)[1]) if seen_live else 0
    grown = seen_live and covered > (prepared or 0)
    client = HistoryClient(http, pause=PAUSE_SECONDS)
    started = time.monotonic()
    summary: dict = {"season": season, "errors": {}, **({"through": through} if through is not None else {})}
    try:
        _prepare_steps(session, season, client, force, through, grown, summary, on_step)
        if seen_live and not summary["errors"]:
            done = system_status.read(session, LIVE_KEY) or {}
            system_status.record(session, LIVE_KEY, {**done, str(season): covered})
    finally:
        client.close()
        replay_pool.clear_cache()           # a season loaded before this import is read again
    summary["requests"], summary["seconds"] = client.requests, round(time.monotonic() - started, 1)
    return summary


def _prepare_steps(session: Session, season: int, client: HistoryClient, force: bool, through: int | None,
                   grown: bool, summary: dict, on_step: Callable[[str], None] | None) -> None:
    """prepare_season's steps, each one's result (or HistoryError type) into `summary`."""
    def run(step: str, work: Callable[[], dict]) -> None:
        if on_step:
            on_step(step)
        try:
            result = work()
        except HistoryError as exc:
            session.rollback()
            result = {"errors": {step: type(exc).__name__}}
        summary["errors"].update(result.pop("errors", {}))
        summary[step] = result

    run("game_results", lambda: load_game_results(session, season, force and through is None))
    summary["defenses"] = ensure_defenses(session)
    if "crosswalk" in summary["errors"]:              # nothing is stored without ids; the next run retries
        skipped = {"skipped": "player ids not synced"}       # snap counts match players by their PFR id
        for step in ("snaps", "adp", "dynasty_adp", "draft_picks", "birth_dates", "experts", "projections", "injuries"):
            summary[step] = skipped
        return
    run("snaps", lambda: load_snaps(session, season, force))
    if season <= replay_live.SUPPORTED_SEASONS[-1]:
        run("adp", lambda: load_adp(session, season, client, force))
    else:                                           # a season the app saw live: FFC may never get a list
        from services.replay_live_data import load_live_adp
        run("adp", lambda: load_live_adp(session, season, client, force))
    from services import replay_dynasty_data        # it imports this module
    run("dynasty_adp", lambda: replay_dynasty_data.load_dynasty_adp(session, season, client, force))
    run("draft_picks", lambda: replay_dynasty_data.load_draft_picks(season))
    run("birth_dates", lambda: replay_birth_dates.load_birth_dates(season, force))
    run("experts", lambda: load_expert_ranks(session, season, force or grown))
    run("projections", lambda: load_projections(session, season, client, force, through))
    # Reloaded whenever ADP was: that step may have created players the tags must be matched to.
    run("injuries", lambda: load_injuries(session, season, force or grown or not summary["adp"].get("skipped")))


def _state(season: int, state: str, step: str | None, error: str | None = None) -> dict:
    return {"season": season, "status": state, "step": step, "error": error}


def status(session: Session) -> dict | None:
    """The last prepare: {"season", "status": "running" | "done" | "failed", "step", "error", "updated_at"}."""
    value = system_status.read(session, STATUS_KEY)
    if value and value.get("status") == "running" and not _prepare_lock.locked():
        return {**value, "status": "failed", "error": "Interrupted"}      # the app stopped mid-import
    return value


def load_results(seasons: list[int]) -> tuple[str, ...]:
    """The newest real results, loaded as services/auto_update does (populate_stats.load_data, on the app's own
    engine; one load at a time, its LOAD_LOCK). Returns the downloads that failed: the loaders skip those and
    keep the old rows, so without this a failed fetch would read as "no new games yet"."""
    from database.populate_stats import load_data

    return load_data(seasons)


@contextmanager
def exclusive() -> Iterator[bool]:
    """Whether no season import and no stats load is running, held for the block: a refresh's rebuild reads the
    tables they write, and what it reads is frozen into a save for good. Never waits: False when either runs."""
    from database.populate_stats import LOAD_LOCK

    held: list = []
    try:
        for lock in (_prepare_lock, LOAD_LOCK):
            if not lock.acquire(blocking=False):
                break
            held.append(lock)
        yield len(held) == 2
    finally:
        for lock in reversed(held):
            lock.release()


def busy_status(session: Session, season: int) -> dict:
    """The status to poll while `exclusive` is refused: the running import's, else a stats load's (no record of
    its own: the 6-hourly update)."""
    value = system_status.read(session, STATUS_KEY)
    if value and value.get("status") == "running":
        return value
    # Nothing on record is running: a refresh's rebuild or a stats load holds the lock for a moment. `busy` tells the
    # caller that nothing was started for it, so it asks again (the record still shows the last import's "done").
    return {**_state(season, "running", None), "busy": True}


def _run_prepare(bind: Engine, season: int, force: bool, results: bool = False) -> None:
    at = ["results" if results else "starting"]         # the step running now, for a failure's status

    def on_step(session: Session, step: str) -> None:
        at[0] = step
        system_status.record(session, STATUS_KEY, _state(season, "running", step))

    try:
        with Session(bind) as session:
            try:
                problems: set[str] = set()
                if results:                             # a live league's refresh: the newest weeks first
                    on_step(session, "results")
                    failed = load_results([season])     # any feed of the load, not only the game results
                    if failed:
                        problems.add("downloads failed: " + ", ".join(failed[:FAILED_SHOWN]))
                summary = prepare_season(session, season, force=force, on_step=lambda step: on_step(session, step))
                problems |= set(summary["errors"].values())
                system_status.record(session, STATUS_KEY, _state(season, "done", None, ", ".join(sorted(problems)) or None))
            except Exception as exc:                    # never let a background thread die silently
                log.exception("replay prepare failed")
                session.rollback()
                system_status.record(session, STATUS_KEY, _state(season, "failed", at[0], type(exc).__name__))
    finally:
        replay_experts.clear_cache()
        _prepare_lock.release()


def start_prepare(season: int, bind: Engine | None = None, force: bool = False, results: bool = False) -> dict:
    """Prepare a season on a background thread; poll status(). Only one runs at a time: while one is
    running this returns ITS status (maybe another season; "running" for this season while a refresh's rebuild
    holds the lock, so the caller polls and asks again) and starts nothing. `results`: first load the
    season's newest real results (`load_results`, step "results"), as a live league's refresh needs."""
    if bind is None:
        from database.db import engine as bind
    with Session(bind) as session:
        _check_season(season, session)
        if not _prepare_lock.acquire(blocking=False):     # an import, or a refresh's rebuild (`exclusive`, which
            return busy_status(session, season)           # writes no record: never answer with a stale "done")
        started = _state(season, "running", "starting")
        system_status.record(session, STATUS_KEY, started)
    threading.Thread(target=_run_prepare, args=(bind, season, force, results), name="replay-prepare", daemon=True).start()
    return started


def parse_seasons(text: str) -> list[int]:
    """'2018-2025' or '2019,2023' -> the seasons, in order."""
    seasons: list[int] = []
    for part in text.split(","):
        first, _, last = part.strip().partition("-")
        seasons.extend(range(int(first), int(last or first) + 1))
    return seasons


def main(argv: list[str] | None = None) -> None:
    from database.create_tables import ensure_schema
    from database.db import engine

    parser = argparse.ArgumentParser(description="Import past seasons for Replay League.")
    parser.add_argument("--seasons", required=True, help="e.g. 2018-2025 or 2019,2023")
    parser.add_argument("--force", action="store_true", help="re-import what is already stored")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)      # house rule: request URLs stay out of logs
    logging.getLogger("alembic").setLevel(logging.WARNING)
    print(f"Database: {engine.url.render_as_string(hide_password=True)} (schema {ensure_schema(engine)})")
    failed = False
    for season in parse_seasons(args.seasons):              # one expert archive download serves every season
        with Session(engine) as session:
            try:
                summary = prepare_season(session, season, force=args.force)
            except Exception as exc:
                log.exception("season %s failed", season)
                summary = {"season": season, "errors": {"prepare": type(exc).__name__}}
        print(json.dumps(summary, indent=1))
        failed = failed or bool(summary.get("errors"))
    replay_experts.clear_cache()
    if failed:
        raise SystemExit(1)                         # so a script can tell an import went wrong


if __name__ == "__main__":
    main()
