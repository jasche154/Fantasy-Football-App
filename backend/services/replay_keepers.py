"""Replay League: a keeper league's keepers (phase "keepers", between seasons; re-exported by replay_offseason).

Each team keeps up to `settings.keepers` of its players; everyone else is released (no waivers: the draft takes
them) and a full snake redraft follows, without each team's keeper rounds. What a keeper costs
(`settings.keeper_cost`):

- "free": a team's K keepers take its rounds 1..K (in the order chosen).
- "round": the round he was drafted in (`State.draft_round`), one round earlier each further year he is kept
  (`State.kept`: kept into the season just played); a player with no entry (picked up off waivers) costs the last
  round. Two keepers of one team at the same round: the second costs the round before (and so on; a clash at round
  1 takes the earliest free round after it).

A CPU keeps the players worth most over what their round usually buys (the chart value of that round's middle
pick, from the whole pool's values now), only while that is above zero; a keeper must leave the roster able to end
the draft legal. Reads the new season as of week 0 only (the Knowledge given).
"""
from collections.abc import Sequence
from dataclasses import replace

from services import replay_state as rs
from services.replay_state import Settings, State
from services.replay_values import Knowledge, lineup_holes

KeeperRounds = dict[int, int]            # player id -> the round he is kept in


def _base_cost(state: State, settings: Settings, player_id: int) -> int:
    """His cost under "round" before clashes: his last draft round, one earlier if he was kept into last season."""
    drafted = state.draft_round.get(player_id)
    if drafted is None:
        return settings.rounds
    return max(1, drafted - 1) if player_id in state.kept else drafted


def keeper_options(state: State, settings: Settings, know: Knowledge) -> dict[int, list[tuple[int, int | None]]]:
    """{team id: [(player id, cost round, None under "free")]} for every player each team holds."""
    free = settings.keeper_cost == "free"
    return {team.id: [(pid, None if free else _base_cost(state, settings, pid)) for pid in rs.held(team)]
            for team in state.teams}


def _rounds(state: State, settings: Settings, kept: Sequence[int]) -> KeeperRounds:
    """The round each of a team's keepers takes (`kept` in the team's order of preference)."""
    if settings.keeper_cost == "free":
        return {pid: index for index, pid in enumerate(kept, start=1)}
    used: KeeperRounds = {}
    for pid in sorted(kept, key=lambda p: _base_cost(state, settings, p)):      # stable: preference breaks ties
        round_ = _base_cost(state, settings, pid)
        while round_ in used.values() and round_ > 1:
            round_ -= 1
        while round_ in used.values():                # clashed down to round 1: the earliest free round after
            round_ += 1
        used[pid] = round_
    return used


def _legal(know: Knowledge, settings: Settings, kept: Sequence[int]) -> bool:
    return lineup_holes([know.by_id[pid].position for pid in kept], settings) <= settings.rounds - len(kept)


def _buys(know: Knowledge, settings: Settings) -> list[float]:
    """Chart values best first: what pick n usually buys is the n-th best value in the pool."""
    return sorted((value.chart for value in know.values), reverse=True)


def _round_value(buys: Sequence[float], settings: Settings, round_: int) -> float:
    pick = (round_ - 1) * settings.teams + settings.teams // 2
    return buys[min(pick, len(buys) - 1)] if buys else 0.0


def _cpu_keepers(state: State, settings: Settings, know: Knowledge, team: rs.Team, buys: Sequence[float]) -> list[int]:
    held = [pid for pid in rs.held(team) if pid in know.by_id]
    chart = {pid: know.by_id[pid].chart for pid in held}
    kept: list[int] = []
    if settings.keeper_cost == "free":
        for pid in sorted(held, key=lambda p: (-chart[p], p)):
            if len(kept) < settings.keepers and chart[pid] > _round_value(buys, settings, len(kept) + 1) \
                    and _legal(know, settings, [*kept, pid]):
                kept.append(pid)
        return kept
    surplus = {pid: chart[pid] - _round_value(buys, settings, _base_cost(state, settings, pid)) for pid in held}
    for pid in sorted(held, key=lambda p: (-surplus[p], p)):
        if len(kept) < settings.keepers and surplus[pid] > 0 and _legal(know, settings, [*kept, pid]):
            kept.append(pid)
    return kept


def _check_user(state: State, settings: Settings, know: Knowledge, player_ids: Sequence[int]) -> list[int]:
    ids = [int(pid) for pid in player_ids]
    held = rs.held(rs.user_team(state))
    if len(set(ids)) != len(ids):
        raise ValueError("A keeper is listed twice.")
    if len(ids) > settings.keepers:
        raise ValueError(f"You can keep at most {settings.keepers} players.")
    if any(pid not in held for pid in ids):
        raise ValueError("You can only keep players on your roster.")
    if not _legal(know, settings, ids):
        raise ValueError("Those keepers leave too few picks to fill your starting lineup: keep fewer at one position.")
    return ids


def keeper_order(state: State) -> list[int]:
    """The keeper draft's round-1 order: worst first by last season's final places."""
    return [row.team_id for row in sorted(state.history[-1].standings, key=lambda row: -row.place)]


def _slots(settings: Settings, order: Sequence[int], taken: dict[int, set[int]]) -> tuple[tuple[int, int], ...]:
    """The snake over settings.rounds without each team's keeper rounds (`taken`: team -> rounds)."""
    slots = []
    for round_ in range(1, settings.rounds + 1):
        for team in (order if round_ % 2 else order[::-1]):
            if round_ not in taken[team]:
                slots.append((round_, team))
    return tuple(slots)


def choose_keepers(state: State, settings: Settings, know: Knowledge, player_ids: Sequence[int], seed: int) -> State:
    """The user keeps `player_ids` (in order of preference: under "free" the first takes round 1), the CPUs choose,
    everyone else is released, and the keeper draft opens (phase "draft", kind "keeper"). `seed` is unused."""
    if state.phase != "keepers":
        raise ValueError("Keepers are chosen between seasons, before the draft.")
    mine, buys = _check_user(state, settings, know, player_ids), _buys(know, settings)
    keeps = {team.id: mine if team.is_user else _cpu_keepers(state, settings, know, team, buys) for team in state.teams}
    rounds = {team_id: _rounds(state, settings, kept) for team_id, kept in keeps.items()}
    kept_ids = {pid for kept in keeps.values() for pid in kept}
    draft_round = {pid: r for pid, r in state.draft_round.items() if pid not in rs.rostered(state) or pid in kept_ids}
    for by_player in rounds.values():
        draft_round.update(by_player)
    order = keeper_order(state)
    kept_state = replace(state, teams=tuple(replace(t, roster=tuple(keeps[t.id]), ir=()) for t in state.teams),
                         draft_round=draft_round, kept=tuple(sorted(kept_ids)), phase="draft", draft_kind="keeper",
                         draft_order=tuple(order),
                         slots=_slots(settings, order, {team: set(r.values()) for team, r in rounds.items()}))
    for team in kept_state.teams:
        if keeps[team.id]:
            names = ", ".join(f"{know.by_id[pid].name} (round {rounds[team.id][pid]})" for pid in keeps[team.id])
            kept_state = rs.add_event(kept_state, "draft", team.id, f"{team.name} kept {names}", keeps[team.id])
    return kept_state
