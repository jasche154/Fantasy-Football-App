"""Replay League trades: what a deal does to the rosters (re-exported by replay_trades, which documents the rules).

`landing` puts each player where he arrives (a player from the other team's IR slot takes a free IR slot), a CPU
cuts with `cpu_drops` and the user names his own (`user_drops`), and `cover` finds the free agents
(`free_agents`) for the starting slots a deal leaves empty. Pure.
"""
from collections import Counter
from collections.abc import Sequence

from services import replay_fans, replay_ir, replay_state as rs, replay_values as rv
from services.replay_pool import SKILL
from services.replay_state import Settings, State, Team
from services.replay_values import Knowledge


def positions(know: Knowledge, player_ids: Sequence[int]) -> list[str]:
    return [know.by_id[pid].position for pid in player_ids]


def landing(team: Team, other: Team, sends: tuple[int, ...], receives: tuple[int, ...],
            slots: int = replay_ir.IR_SLOTS, taxi_slots: int = 0) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """(active roster, IR) after the deal, before drops: a player from `other`'s IR slot takes a free IR slot
    (`slots`: the league's Settings.ir_slots), one from its taxi squad an open taxi spot (`taxi_landing`, not in
    either)."""
    roster = [pid for pid in team.roster if pid not in sends]
    ir = [pid for pid in team.ir if pid not in sends]
    taxi = taxi_landing(team, other, sends, receives, taxi_slots)
    for pid in (pid for pid in receives if pid not in taxi):
        (ir if pid in other.ir and len(ir) < slots else roster).append(pid)
    return tuple(roster), tuple(ir)


def taxi_landing(team: Team, other: Team, sends: tuple[int, ...], receives: tuple[int, ...],
                 taxi_slots: int) -> tuple[int, ...]:
    """The taxi squad after the deal: a player from `other`'s taxi squad takes an open spot (`taxi_slots`: the
    league's), else he joins the active roster. Every one is eligible: a team with a stale taxi player can't
    trade (replay_taxi.blocked_reason)."""
    taxi = [pid for pid in team.taxi if pid not in sends]
    for pid in receives:
        if pid in other.taxi and len(taxi) < taxi_slots:
            taxi.append(pid)
    return tuple(taxi)


def user_drops(team: Team, settings: Settings, kept: Sequence[int], drops: tuple[int, ...]) -> tuple[int, ...]:
    """The user's own choice of who to cut, which must cover the overflow exactly. Drops a deal with room to spare
    doesn't need are ignored (testers' 422: a drop picked before the deal changed), once they are valid."""
    over = max(0, len(kept) - settings.roster_size)
    if len(set(drops)) != len(drops) or any(pid not in team.roster or pid not in kept for pid in drops):
        raise ValueError("You can only drop players who are on your roster and not part of the trade.")
    if not over:
        return ()
    if len(drops) != over:
        raise ValueError(f"This trade leaves you {over} over the roster limit of {settings.roster_size}: "
                         f"choose exactly {over} to drop.")
    return drops


def _over_limit(settings: Settings, know: Knowledge, roster: Sequence[int], ir: Sequence[int],
                before: Sequence[int]) -> str | None:
    """A skill position the roster and IR slot hold more of than its limit and than `before` the deal did."""
    had, held = Counter(positions(know, before)), Counter(positions(know, [*roster, *ir]))
    return next((pos for pos in SKILL if held[pos] > max(rv.position_cap(pos, settings), had[pos])), None)


def cpu_drops(settings: Settings, know: Knowledge, kept: Sequence[int], ir: Sequence[int] = (),
              before: Sequence[int] = ()) -> tuple[int, ...] | None:
    """Who a CPU cuts to get back to the roster limit, and within every position limit the deal takes it past
    (`before`: what it held; Colston Loveland as a third tight end was cut the next week): its lowest
    healthy-chart skill players (at that position) that leave the lineup legal. Never a kicker or a defense.
    None when nobody can go."""
    roster, drops = list(kept), []
    while len(roster) > settings.roster_size or _over_limit(settings, know, roster, ir, before):
        crowded = _over_limit(settings, know, roster, ir, before)
        legal = rv.can_field_lineup(positions(know, roster), settings)
        skill = sorted((know.by_id[pid] for pid in roster if know.by_id[pid].position in SKILL
                        and crowded in (None, know.by_id[pid].position)),
                       key=lambda v: (v.healthy_chart, v.healthy_value, v.ros_ppg, v.player_id))
        cut = next((v.player_id for v in skill if not legal or rv.can_field_lineup(
            positions(know, [pid for pid in roster if pid != v.player_id]), settings)), None)
        if cut is None:
            return None
        roster.remove(cut)
        drops.append(cut)
    return tuple(drops)


def free_agents(state: State, know: Knowledge) -> list[int]:
    """Who could fill a slot a trade empties, best first: unrostered, not out, and free once waivers clear.
    In the open phase that excludes players on waivers (`state.locked`). In the waivers phase everyone
    unrostered is on waivers and the cover waits for them to clear (`replay_cover.cpu_cover`), so it is
    anyone the user hasn't claimed (a CPU's own claim may take one; the next best then covers)."""
    claimed = {claim.add for claim in state.claims if state.phase == "waivers"}
    taken = rs.rostered(state) | (claimed if state.phase == "waivers" else set(state.locked))
    pool = (v for v in know.values if v.player_id not in taken and not v.out)
    return [v.player_id for v in sorted(pool, key=lambda v: (-v.chart, -v.ros_ppg, v.player_id))]


def cover(know: Knowledge, settings: Settings, roster: Sequence[int], pool: Sequence[int],
          used: frozenset[int] = frozenset(), team: Team | None = None) -> tuple[int, ...] | None:
    """One free agent from `pool` (best first) per starting slot `roster` cannot fill, none in `used`; None
    when a slot has nobody eligible. () for a legal roster. A fan (`team`) takes his rival's player only when
    nobody else can play the slot, as replay_cover does."""
    picked: list[int] = []
    for slot in rv.missing_slots(positions(know, roster), settings):
        eligible = [pid for pid in pool if pid not in used and pid not in picked
                    and know.by_id[pid].position in rv.eligible(slot)]
        welcome = [pid for pid in eligible if team is None or not replay_fans.banned(team, know.by_id[pid].team)]
        found = next(iter(welcome or eligible), None)
        if found is None:
            return None
        picked.append(found)
    return tuple(picked)
