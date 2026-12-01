"""Replay League: refreshing a live league once the NFL has really played more weeks.

A live league (real through week N, simulated from Settings.sim_from = N + 1) is frozen at creation
(services/replay_blob.py), so new real data never reaches it on its own. Until it plays its first simulated
week the user may refresh it: the whole season is rebuilt with sim_from = M + 1, M the last real week usable now
(`usable_through`), from a fresh server-side seed. Simulated weeks are one connected story, so a refresh never
swaps a single week; nothing of the old simulation is kept but the players the league may point at (`carry_over`).
A league whose every week is real after a refresh reads as a replay (`shown_sim_from`).

`Settings.live_only` makes a live league wait for the real games: it never plays a simulated week (`waiting`).
The pure parts read only settings and state (the engine and the views import them, so the database half's
imports stay inside its functions); `usable_through`, `rebuilt` and `save` touch the database.
"""
from dataclasses import replace
from types import MappingProxyType

from sqlalchemy.orm import Session

from database.models import ReplayLeague
from services import replay_state as rs
from services.replay_pool import SeasonData
from services.replay_state import Settings, State

NOT_LIVE = "Only a league on the season in progress can refresh."
REFRESH_PHASES = ("waivers", "open")
PAST_TABLES = ("actual", "box", "scores", "usage")      # results of the weeks the league already knew: kept as they were


# ---------------- pure ----------------

def is_live(settings: Settings, last_week: int) -> bool:
    """A live-kind league: real for a while, with at least one simulated week left."""
    return settings.sim_from is not None and 2 <= settings.sim_from <= last_week


def shown_sim_from(settings: Settings, last_week: int) -> int | None:
    """Summary.sim_from: None once every week is real (the league then reads as a replay, though its settings keep
    sim_from so the frozen season stays what it plays)."""
    return None if settings.sim_from is not None and settings.sim_from > last_week else settings.sim_from


def problem(settings: Settings, state: State, last_week: int) -> str | None:
    """Why this league can't refresh now, or None when it can."""
    if not is_live(settings, last_week):
        return NOT_LIVE
    if state.phase == "complete":
        return "This season is over."
    if state.phase not in REFRESH_PHASES:
        return "Finish the draft first."
    if state.week > settings.sim_from:
        return (f"This league has played week {settings.sim_from}, its first simulated week: its history no longer "
                "matches the real season.")
    return None


def status(settings: Settings, state: State, last_week: int) -> dict:
    """Summary.refresh: {allowed, reason}; reason None when allowed or the league is not a live one at all."""
    reason = problem(settings, state, last_week)
    return {"allowed": reason is None, "reason": reason if is_live(settings, last_week) else None}


def waiting(settings: Settings, state: State) -> bool:
    """A live_only league whose next week to play is simulated: it waits for the real games and a refresh."""
    return settings.live_only and settings.sim_from is not None and state.week >= settings.sim_from


def carry_over(old: SeasonData, new: SeasonData, old_from: int) -> SeasonData:
    """The rebuilt season `new`, kept continuous with what the league already holds (`old`, simulated from
    `old_from`): every old player missing from the new pool is carried over (no roster, pick, offer, event or
    lineup points at an unknown id), every old player keeps his ADP (the draft was held on it: a league that
    started now drafted on a simulated market), and the results of the weeks before `old_from` stay as the league
    saw them (a stat correction since then never rewrites a played week)."""
    players = {**old.players, **{pid: _old_adp(old.players.get(pid), p) for pid, p in new.players.items()}}
    gone = old.players.keys() - new.players.keys()
    past = {name: MappingProxyType({**{k: v for k, v in getattr(new, name).items() if k[1] >= old_from},
                                    **{k: v for k, v in getattr(old, name).items() if k[1] < old_from}})
            for name in PAST_TABLES}
    # Everyone the league could see (SeasonData.as_of admits a player by his ADP, a game or a projection so far)
    # must still be seen: his only record may have been the old simulated projection of week old_from.
    # shortcut: a 0.0 week-1 projection keeps such a player listed. Store a "known" set if that ever needs more.
    seen = ({pid for pid, week in past["actual"] if week < old_from}
            | {pid for pid, week in new.projected if week <= old_from})
    ghosts = {(pid, 1): 0.0 for pid in old.as_of(old_from).players.keys() | gone
              if players[pid].adp is None and pid not in seen}
    teams = {**{pid: tuple(game for game in old.team_by_week[pid] if game[0] < old_from)     # his past box scores' teams
                for pid in gone if pid in old.team_by_week}, **new.team_by_week}
    # dynasty_adp is a dynasty league's board (replay_dynasty.view): kept like the ADP it drafted on
    return replace(new, players=MappingProxyType(players), scoring_adp=old.scoring_adp, adp_format=old.adp_format,
                   dynasty_adp=old.dynasty_adp, rookie_adp=old.rookie_adp, experience=old.experience,
                   projected=MappingProxyType({**new.projected, **ghosts}), team_by_week=MappingProxyType(teams), **past)


def _old_adp(old, new):
    if old is None:
        return new
    return replace(new, adp=old.adp, adp_stdev=old.adp_stdev, adp_team=old.adp_team)


# ---------------- database ----------------

def usable_through(session: Session, season: int) -> int:
    """M: the last real week a refresh can take now: its results are final (replay_live.progress) and the replay
    tables cover it, read off the tables themselves (projections for every week, replay_readiness' rule; injury
    tags loaded that far). Not replay_data's record of its last clean prepare: one failing source would hold a
    league back for good. Expert ranks may lag: the chart then reads the newest ones it has."""
    from sqlalchemy import func, select

    from database.models import ReplayInjury, ReplayProjection

    through = results_through(session, season)
    weeks = set(session.scalars(select(ReplayProjection.week).distinct().where(ReplayProjection.season == season)))
    projected = 0
    while projected + 1 in weeks:
        projected += 1
    tagged = session.scalar(select(func.max(ReplayInjury.week)).where(ReplayInjury.season == season)) or 0
    return min(through, projected, tagged)


def results_through(session: Session, season: int) -> int:
    """The last week whose real results are final, whatever the replay tables cover."""
    from services import replay_live

    return replay_live.progress(session, season)[0]


def rebuilt(session: Session, settings: Settings, seed: int, old: SeasonData, old_from: int
            ) -> tuple[bytes, SeasonData]:
    """(save bytes, season) of the league's season rebuilt under `settings` (sim_from moved on) from a fresh
    `seed`, carried over (`carry_over`) from the season it held, `old`, simulated from `old_from`."""
    from services import replay_blob, sim_setup

    fresh = sim_setup.season_data(session, settings, seed, market=False)
    return replay_blob.freeze(carry_over(old, fresh, old_from))


def save(session: Session, row: ReplayLeague, state: State, settings: Settings, through: int, blob: bytes,
         data: SeasonData) -> None:
    """The rebuilt season and the new settings in one transaction (state unchanged), then cached."""
    from services import replay_blob

    replay_blob.replace_season(session, row.id, through, blob)
    rs.save(session, row, state, settings)
    replay_blob.remember(session, row.id, data)
