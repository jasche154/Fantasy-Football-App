"""Replay League: a dynasty league's yearly rookie draft (its order and the cut-down after it: replay_offseason).

The pool is every unrostered player in his first NFL season, `SeasonData.experience` 0: a preseason fact, so the
draft knows nothing a real one would not. It is held as if a few weeks after the NFL draft: ranked by the season's
rookie-draft ADP; a rookie without one (a class FFC has no list for, or one the list leaves out or names in a way
the import could not match) by the rookie-list place his NFL pick and position usually get, on the same scale
(`SeasonData.rookie_stand_in`, services/replay_rookie_order.py: its fit places a drafted rookie a list leaves out
after that list, so a late pick still lands behind it); an undrafted one last, by the redraft ADP, then the week-1
projection; kickers and defenses after every skill rookie. A league that starts two QBs moves its drafted rookie QBs up (`_superflex_places`: no superflex rookie
list exists, so a hand-set rule). A CPU takes the best rookie by that rank, as it drafts a startup: the rank plus
Normal(0, sigma x its chaos) noise (sigma fitted on the rookie lists' own spread), times its lean for the position;
no roster-construction rules (rosters may run over the limit until the cut-down). Imports only the state and the pool: replay_draft dispatches to it.
"""
import math
from collections.abc import Mapping
from functools import lru_cache
from types import MappingProxyType

from services import replay_pool, replay_slots, replay_state as rs
from services.replay_pool import PoolPlayer, SeasonData
from services.replay_state import Settings, State

# A rookie's draft-slot spread: fitted on FFC's rookie lists 2018-2025 (269 rookies, each list's stdev against its ADP,
# weighted by times drafted: sd = 0.99 + 0.127 x ADP). The startup draft's 2.0 + 0.11 x ADP it used before is twice the
# market's spread at the top (the first six rookies: sd 1.0 against 2.3) and let a CPU take a rookie the board had in
# round 2 in the middle of round 1 (2020: Antonio Gandy-Golden, 14th, at 1.06; FFC's earliest pick of him was 9).
SIGMA_BASE, SIGMA_PER_PICK = 1.0, 0.127
MIN_DRAW = 0.5
KDST = ("K", "DST")
WINDOW = 3                              # rounds of the best rookies left a CPU looks at


def rookie_pool(state: State, known: SeasonData, superflex: bool = False, whole: bool = False) -> list[PoolPlayer]:
    """Unrostered rookies (`known.experience` 0), best first (module docstring); `superflex`: a league that starts two
    QBs (replay_slots.two_qb), its rookie QBs at their superflex places (`_superflex_places`). `whole`: the pool this
    draft started with, its own picks included (the draft room's ranks, which a pick must not renumber)."""
    taken = rs.rostered(state) - ({pick.player_id for pick in state.picks} if whole else set())
    return sorted((p for p in known.players.values()
                   if known.experience.get(p.player_id) == 0 and p.player_id not in taken),
                  key=lambda p: _key(known, p, superflex))


def _key(known: SeasonData, player: PoolPlayer, superflex: bool) -> tuple:
    pid = player.player_id
    kdst = player.position in KDST         # after every skill rookie: a redraft ADP must not lift a kicker over them
    adp = board_adp(known, pid, superflex)
    if adp is not None:                     # one scale: the board's ADP column is the order the CPUs draft by
        return (kdst, 0, adp, known.rookie_stand_in.get(pid, (0.0, math.inf))[1], pid)
    return (kdst, 1, player.adp is None, player.adp or 0.0, -known.projection(pid, 1), pid)


def board_adp(known: SeasonData, player_id: int, superflex: bool = False) -> float | None:
    """The rookie-draft ADP the pool ranks him by: his rookie-list ADP, else his stand-in place read as an ADP on
    that list (`_as_adp`), else None. `superflex`: a drafted rookie QB's superflex place (`_superflex_places`) read the same way."""
    moved = _superflex_places(known).get(player_id) if superflex else None
    if moved is not None:
        return round(_as_adp(_list_adps(known), moved), 2)
    if player_id in known.rookie_adp:
        return known.rookie_adp[player_id]
    stand_in = known.rookie_stand_in.get(player_id)
    return round(_as_adp(_list_adps(known), stand_in[0]), 2) if stand_in else None


# Hand-set, a deliberate exception to "fitted, not hand-set": there is no superflex rookie list to fit on (FFC's rookie
# lists are 1-QB leagues'). In a league that starts two QBs a drafted rookie QB goes at the geometric mean of his place
# on the 1-QB board and his rank by NFL overall pick among the class's drafted QB / RB / WR / TE (`_superflex_places`):
# the 1-QB list has superflex first-rounders a round late (2020: Burrow 11th, Tua 15th, Herbert 19th) and raw NFL order,
# where the NFL's own need for QBs sets the price, a few places early (2019: Daniel Jones 2nd); the geometric mean
# (pick values fall geometrically) puts the QBs real superflex rookie drafts took in round 1 in 2019-2023 in the first
# 14 places (Murray 2nd; Burrow 4th, Tua 7th, Herbert 10th; Lawrence 3rd, Lance 7th, Wilson 8th, Fields 10th, Mac
# Jones 14th; Pickett 12th; Young 4th, Stroud 5th, Richardson 7th), the rest of the board in its 1-QB order.
@lru_cache(maxsize=8)
def _superflex_places(known: SeasonData) -> Mapping[int, float]:
    """{drafted rookie QB: sqrt(his place on the 1-QB board x his rank by NFL overall pick among the class's drafted
    QB / RB / WR / TE), never later than that 1-QB place} (the comment above); the class whole, taken or not, so a
    place never moves during the draft."""
    rookies = sorted((p for p in known.players.values() if known.experience.get(p.player_id) == 0),
                     key=lambda p: _key(known, p, False))
    place = {p.player_id: n for n, p in enumerate(rookies, start=1)}
    by_pick = sorted((known.rookie_stand_in[pid][1], pid) for pid in place if pid in known.rookie_stand_in)
    return MappingProxyType({pid: min(math.sqrt(place[pid] * n), place[pid]) for n, (_, pid) in enumerate(by_pick, start=1)
                             if known.players[pid].position == "QB"})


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
    pool = rookie_pool(state, known, replay_slots.two_qb(settings.starters))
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
superflex_places = _superflex_places         # read by replay_dynasty_value.floors (the same places)
replay_pool.EVICT_HOOKS.append(_superflex_places.cache_clear)
