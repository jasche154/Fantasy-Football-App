"""Replay League: a dynasty league's yearly rookie draft (its order and the cut-down after it: replay_offseason).

The pool is every unrostered player in his first NFL season, `SeasonData.experience` 0: a preseason fact, so the
draft knows nothing a real one would not. It is held as if a few weeks after the NFL draft: ranked by the season's
rookie-draft ADP; a rookie without one (a class FFC has no list for, or one the list leaves out or names in a way
the import could not match) by the rookie-list place his NFL pick and position usually get, on the same scale
(`SeasonData.rookie_stand_in`, services/replay_rookie_order.py: its fit places a drafted rookie a list leaves out
after that list, so a late pick still lands behind it); an undrafted one last, by the redraft ADP, then the week-1 projection. A CPU takes the best rookie by that rank, as it drafts a startup: the rank plus
Normal(0, sigma x its chaos) noise, times its lean for the position; no roster-construction rules (rosters may run
over the limit until the cut-down). Imports only the state and the pool: replay_draft dispatches to it.
"""
import math
from functools import lru_cache

from services import replay_pool, replay_state as rs
from services.replay_pool import PoolPlayer, SeasonData
from services.replay_state import Settings, State

SIGMA_BASE, SIGMA_PER_PICK = 2.0, 0.11   # a rookie's draft-slot spread: the startup draft's rule (replay_draft)
MIN_DRAW = 0.5
WINDOW = 3                              # rounds of the best rookies left a CPU looks at


def rookie_pool(state: State, known: SeasonData) -> list[PoolPlayer]:
    """Unrostered rookies (`known.experience` 0), best first (module docstring)."""
    taken = rs.rostered(state)

    def key(player: PoolPlayer) -> tuple:
        pid = player.player_id
        adp = board_adp(known, pid)
        if adp is not None:                 # one scale: the board's ADP column is the order the CPUs draft by
            return (0, adp, known.rookie_stand_in.get(pid, (0.0, math.inf))[1], pid)
        return (1, player.adp is None, player.adp or 0.0, -known.projection(pid, 1), pid)
    return sorted((p for p in known.players.values()
                   if known.experience.get(p.player_id) == 0 and p.player_id not in taken), key=key)


def board_adp(known: SeasonData, player_id: int) -> float | None:
    """The rookie-draft ADP the pool ranks him by: his rookie-list ADP, else his stand-in place read as an ADP on
    that list (`_as_adp`), else None."""
    if player_id in known.rookie_adp:
        return known.rookie_adp[player_id]
    stand_in = known.rookie_stand_in.get(player_id)
    return round(_as_adp(_list_adps(known), stand_in[0]), 2) if stand_in else None


@lru_cache(maxsize=8)
def _list_adps(known: SeasonData) -> tuple[float, ...]:
    """The season's rookie-list ADPs in order (one tuple per season object: a board asks for every row)."""
    return tuple(sorted(known.rookie_adp.values()))


def _as_adp(adps: tuple[float, ...], place: float) -> float:
    """A stand-in place (1 = the first rookie taken, fractional, the list's length + 1 for a drafted rookie a list
    leaves out) as an ADP on this season's list: the ADP of the rookie at that place, read between two places, and
    one pick per place past the list's end. A list's ADPs are average picks, not places (its 40th rookie may go at
    pick 55), so a place compared with them raw would jump the stand-in ahead of the list's tail. No list: the
    place itself."""
    if not adps:
        return place
    if place >= len(adps):
        return adps[-1] + (place - len(adps))
    below = max(1, int(place))
    return adps[below - 1] + (adps[below] - adps[below - 1]) * max(0.0, place - below)


def is_rookie(known: SeasonData, player_id: int) -> bool:
    return known.experience.get(player_id) == 0


def cpu_pick(state: State, settings: Settings, known: SeasonData, seed: int, team: rs.Team, overall: int) -> int:
    """The rookie `team` takes at pick `overall` (the user's team: no noise, no lean)."""
    pool = rookie_pool(state, known)
    if not pool:
        raise ValueError("No rookie is left to draft.")
    window = pool[:WINDOW * settings.teams]
    chaos = 0.0 if team.is_user else team.chaos * rs.DRAFT_CHAOS_SCALE[settings.difficulty]
    noise = rs.rng(seed, "rookie draft", settings.season, overall).standard_normal(len(window))

    def score(index: int) -> float:
        player = window[index]
        # His place in the draft, for listed and unlisted rookies alike (the pool is in rookie-ADP order, the
        # unlisted after): a listed rookie's fixed ADP beside an unlisted one's shrinking place in the pool had
        # CPUs pass over listed rookies once half the list was gone.
        rank = float(overall + index)
        draw = max(MIN_DRAW, rank + float(noise[index]) * (SIGMA_BASE + SIGMA_PER_PICK * rank) * chaos)
        return draw * team.lean.get(player.position, 1.0)
    return window[min(range(len(window)), key=lambda i: (score(i), i))].player_id


replay_pool.EVICT_HOOKS.append(_list_adps.cache_clear)
