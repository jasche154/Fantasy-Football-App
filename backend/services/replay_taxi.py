"""Replay League: the taxi squad (dynasty leagues, `Settings.taxi` spots per team, 0-5).

A rookie or second-year player (`Knowledge.experience`, a preseason fact: NFL seasons before this one, 0 = a
rookie) may be moved from a team's active roster (`Team.roster`) to its taxi squad (`Team.taxi`), which frees his
roster spot. A taxi player never starts and counts against neither the roster limit nor the position limits, but
he can be traded (he lands on the receiver's taxi squad when there is room, `replay_trade_rosters.taxi_landing`).
Activating him needs no eligibility; a team whose taxi player is no longer eligible (a new season made him a
third-year player) is blocked from adds, claims and trades until it activates or drops him, as with IR
(`replay_ir.blocked_reason` asks this module too). Dropping a taxi player is `replay_state.release`.

The shape is replay_ir's, with the experience rule in place of the injury tags. Imports only state and values:
replay_ir imports this module. `cpu_taxi` is the CPUs' three rules, run at the start of a week beside `cpu_ir`.
"""
from collections.abc import Sequence
from dataclasses import replace

from services import replay_state as rs, replay_values as rv
from services.replay_pool import SKILL
from services.replay_state import Settings, State
from services.replay_values import Knowledge, ReplayValue

MAX_EXPERIENCE = 1                 # a rookie (0) or a second-year player (1)
VETERAN = 99                       # experience of a player SeasonData.experience does not list
TAXI_PHASES = ("waivers", "open", "cutdown")   # "cutdown": after a rookie draft, the user over the roster limit


def _name(know: Knowledge, player_id: int | None) -> str:
    value = know.by_id.get(player_id)
    return value.name if value is not None else "that player"


def _names(know: Knowledge, player_ids: Sequence[int]) -> str:
    return ", ".join(_name(know, pid) for pid in player_ids)


def eligible(know: Knowledge, player_id: int) -> bool:
    """A rookie or a second-year player this season (an unlisted player counts as a veteran)."""
    return player_id in know.by_id and know.experience.get(player_id, VETERAN) <= MAX_EXPERIENCE


def ineligible(state: State, know: Knowledge, team_id: int) -> tuple[int, ...]:
    """That team's taxi players who are not eligible now, in taxi order."""
    return tuple(pid for pid in rs.team(state, team_id).taxi if not eligible(know, pid))


def blocked_reason(state: State, know: Knowledge, team_id: int) -> str | None:
    stale = ineligible(state, know, team_id)
    if not stale:
        return None
    team = rs.team(state, team_id)
    if team.is_user:
        many = len(stale) > 1
        return (f"Activate {_names(know, stale)} from the taxi squad to add, claim or trade: "
                + ("they are no longer rookies or second-year players (or drop them)." if many
                   else "he is no longer a rookie or second-year player (or drop him)."))
    return (f"{team.name} can't add, claim or trade for players while {_names(know, stale)} "
            "is on the taxi squad past his second season: activate or drop him first.")


def require_unblocked(state: State, know: Knowledge, team_id: int) -> None:
    reason = blocked_reason(state, know, team_id)
    if reason:
        raise ValueError(reason)


def _check(state: State, settings: Settings) -> None:
    if settings.taxi == 0:
        raise ValueError("This league has no taxi squad.")
    if state.phase not in TAXI_PHASES:
        raise ValueError("Players can only be moved to or from the taxi squad during the season.")


def place(state: State, settings: Settings, know: Knowledge, team_id: int, player_id: int,
          swap: int | None = None) -> State:
    """Move an eligible player from the active roster to an open taxi spot, or, with `swap`, trade places with that
    taxi player (he comes up to the active roster: one move, so the roster's size holds and nobody is dropped)."""
    _check(state, settings)
    team = rs.team(state, team_id)
    if player_id not in know.by_id:
        raise ValueError("That player is not in this season's player pool.")
    name = _name(know, player_id)
    if player_id in team.taxi:
        raise ValueError(f"{name} is already on the taxi squad.")
    if player_id not in team.roster:
        raise ValueError(f"{name} is not on {team.name}'s roster.")
    if not eligible(know, player_id):
        raise ValueError(f"{name} can't go on the taxi squad: only a rookie or a second-year player can.")
    if swap is not None:
        if swap not in team.taxi:
            raise ValueError(f"{name} can't swap with {_name(know, swap)}: he isn't on {team.name}'s taxi squad.")
        swapped = replace(team, roster=tuple(swap if pid == player_id else pid for pid in team.roster),
                          taxi=tuple(player_id if pid == swap else pid for pid in team.taxi))
        return rs.add_event(rs.with_team(state, swapped), "taxi", team_id,
                            f"{team.name} moved {name} to the taxi squad and activated {_name(know, swap)}",
                            (player_id, swap))
    if len(team.taxi) >= settings.taxi:
        raise ValueError(f"{team.name}'s taxi squad is full ({settings.taxi}): swap {name} with a taxi player, "
                         "or activate or drop one first.")
    moved = replace(team, roster=tuple(pid for pid in team.roster if pid != player_id), taxi=(*team.taxi, player_id))
    return rs.add_event(rs.with_team(state, moved), "taxi", team_id,
                        f"{team.name} moved {name} to the taxi squad", (player_id,))


def activate(state: State, settings: Settings, know: Knowledge, team_id: int, player_id: int,
             drop: int | None = None) -> State:
    """Bring a player up from the taxi squad: into an open roster spot, or dropping `drop` (in the cut-down, with
    or without one: the roster is over the limit until the cut-down ends)."""
    _check(state, settings)
    team = rs.team(state, team_id)
    name = _name(know, player_id)
    if player_id not in team.taxi:
        raise ValueError(f"{name} is not on {team.name}'s taxi squad.")
    if drop is not None and drop not in team.roster:
        raise ValueError(f"{team.name} can't drop {_name(know, drop)}: he isn't on the active roster.")
    # the cut-down (after a rookie draft) is over the limit already: an activation adds one to the players to cut
    if state.phase != "cutdown" and len(team.roster) - (drop is not None) >= settings.roster_size:
        raise ValueError(f"The roster is full ({settings.roster_size} players): pick a player to drop to activate {name}.")
    if drop is not None:
        state = rs.release(state, settings, team_id, drop, log=False)     # one event for the move, below
        team = rs.team(state, team_id)
    moved = replace(team, roster=(*team.roster, player_id), taxi=tuple(pid for pid in team.taxi if pid != player_id))
    text = (f"{team.name} activated {name} from the taxi squad"
            + (f", dropping {_name(know, drop)}" if drop is not None else ""))
    return rs.add_event(rs.with_team(state, moved), "taxi", team_id, text,
                        (player_id,) if drop is None else (player_id, drop))


# ---------------- the CPUs ----------------

def _by_value(value: ReplayValue) -> tuple[float, float, float, int]:
    """What a CPU keeps up or on its squad by: the healthy (dynasty) chart, so an injury never sends a prospect down
    or off the roster (replay_hold.worth: a taxi squad is a dynasty league's)."""
    return value.healthy_chart, value.chart, value.healthy_value, -value.player_id


def _bench(settings: Settings, know: Knowledge, team: rs.Team) -> list[ReplayValue]:
    """The eligible players a CPU may send down: not in its best lineup, and never its last healthy backup QB (one
    beyond its QB and SUPERFLEX slots: a bye or an injury needs him; testers saw NFL starters Justin Fields and Mac
    Jones on CPU taxi squads in a 1-QB league)."""
    starting = {pid for ids in rv.best_lineup(know, team.roster, settings).values() for pid in ids}
    healthy_qbs = sum(know.by_id[pid].position == "QB" and not know.by_id[pid].out for pid in team.roster)
    spare_qbs = healthy_qbs - settings.starters.get("QB", 0) - settings.starters.get("SUPERFLEX", 0)
    return [know.by_id[pid] for pid in team.roster if pid not in starting and eligible(know, pid)
            and (know.by_id[pid].position != "QB" or know.by_id[pid].out or spare_qbs > 1)]


def _stash(state: State, settings: Settings, know: Knowledge, team: rs.Team) -> State:
    """Rule 1: with an open taxi spot and no open roster spot, its least valuable eligible bench player goes to
    the taxi squad (until a roster spot is open), which free agency then fills."""
    while len(team.taxi) < settings.taxi and len(team.roster) >= settings.roster_size:
        bench = _bench(settings, know, team)
        if not bench:
            return state
        state = place(state, settings, know, team.id, min(bench, key=_by_value).player_id)
        team = rs.team(state, team.id)
    return state


def _upgrade(state: State, settings: Settings, know: Knowledge, team: rs.Team) -> State:
    """Rule 3: with a full taxi squad, its most valuable taxi player swaps with the least valuable eligible bench
    player while that one is worth less (by chart), so the better one is up where he can play. It cannot loop:
    every swap puts a lower-valued player in place of a higher one on the taxi squad, so its total value only falls
    and the swaps run out (and the roster's size never changes, so rules 1 and 2 are not set off again)."""
    while team.taxi and len(team.taxi) >= settings.taxi:
        bench = _bench(settings, know, team)
        up = max((know.by_id[pid] for pid in team.taxi if pid in know.by_id), key=_by_value, default=None)
        if not bench or up is None:
            return state
        down = min(bench, key=_by_value)
        if _by_value(down) >= _by_value(up):
            return state
        state = place(state, settings, know, team.id, down.player_id, swap=up.player_id)
        team = rs.team(state, team.id)
    return state


def _promote(state: State, settings: Settings, know: Knowledge, team: rs.Team, player_id: int) -> State:
    """Rule 2: an ineligible taxi player comes up, into an open spot, else the least valuable skill player of the
    roster and him goes (himself included) as long as the rest still fields a lineup."""
    if len(team.roster) < settings.roster_size:
        return activate(state, settings, know, team.id, player_id)
    group = [know.by_id[pid] for pid in (*team.roster, player_id)]
    for cut in sorted((v for v in group if v.position in SKILL), key=_by_value):
        if rv.can_field_lineup([v.position for v in group if v is not cut], settings):
            if cut.player_id == player_id:
                return rs.release(state, settings, team.id, player_id, cut.name)
            return activate(state, settings, know, team.id, player_id, drop=cut.player_id)
    return state                                          # nobody can go: it stays blocked


def cpu_taxi(state: State, settings: Settings, know: Knowledge) -> State:
    """Every CPU's taxi moves, in waiver-priority order: each ineligible taxi player activated (or dropped), then
    the stash of rule 1, then the swaps of rule 3. Nothing in a league without a taxi squad or outside TAXI_PHASES;
    never the user's team; a second call changes nothing (each rule stops at its own condition, and rule 3 leaves
    the roster's size and the taxi squad's alone)."""
    if settings.taxi == 0 or state.phase not in TAXI_PHASES:
        return state
    for team_id in state.waiver_order:
        if rs.team(state, team_id).is_user:
            continue
        for player_id in ineligible(state, know, team_id):
            state = _promote(state, settings, know, rs.team(state, team_id), player_id)
        state = _stash(state, settings, know, rs.team(state, team_id))
        state = _upgrade(state, settings, know, rs.team(state, team_id))
    return state
