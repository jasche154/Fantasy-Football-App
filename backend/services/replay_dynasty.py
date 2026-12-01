"""Replay League: the season as a dynasty league prices it.

A dynasty league keeps its players for good, so it prices them on that year's dynasty startup ADP
(SeasonData.dynasty_adp, FantasyFootballCalculator's dynasty list), not the one-season list. `view(data)`:

- every player that list names takes its pick; the players it lacks follow, in their order on the league-scoring
  1-QB list (replay_superflex.one_qb), one pick apart after its last pick; kickers and defenses keep their redraft
  pick (replay_chart.slot_curve floors them at KDST_FIRST_PICK as on any board). A moved player's ADP spread is
  dropped (the draft's own spread by pick stands in: replay_draft). The chart reads the board as it reads any ADP:
  the value curve per position, pre_rank and `star`; expert ranks, form and injuries move a player on top of it.
- superflex: a season on the 2-QB list keeps it in `players` and gets the dynasty board as its league-scoring
  list (`scoring_adp`), so replay_superflex.view places each QB at the dynasty pick of the non-QB slot the 2-QB
  list puts him in.
- no dynasty list (a season FFC has none for, a simulated future): `data` itself (redraft prices).

Measured (`python -m services.replay_chart_eval --dynasty`, 2018-2025 on the real lists): the preseason chart's
Spearman correlation with real points over replacement summed over seasons S..S+2 is 0.602 on this view against
0.578 for the redraft chart (mean of 2018-2023, the six seasons with three to sum: higher in five, equal in 2023;
0.603 vs 0.585 over all eight). By position over all eight it gains at RB (0.657 vs 0.652) and WR (0.607 vs
0.582) and loses at QB (0.523 vs 0.549) and TE (0.480 vs 0.518). Also replacing the experts' preseason ranks with
the board's position ranks scored worse (0.595 on the six) and was left out.

Cached per season object; `view(data.as_of(w))` is `view(data).as_of(w)`, so a view's as_of copies are the
season's own. `for_league` is the one place a league's season passes through on its way to the engine and the
views.
"""
from collections.abc import Mapping
from dataclasses import replace
from functools import lru_cache
from types import MappingProxyType

from services import replay_pool, replay_superflex
from services.replay_adp_format import TWO_QB
from services.replay_pool import PoolPlayer, SeasonData
from services.replay_state import Settings

KDST = ("K", "DST")


def board(dynasty: Mapping[int, float], players: Mapping[int, PoolPlayer]) -> dict[int, float]:
    """{player: dynasty pick} for `players` on their redraft list (module docstring)."""
    listed = {pid: adp for pid, adp in dynasty.items() if pid in players and players[pid].position not in KDST}
    last = max(listed.values(), default=0.0)
    tail = sorted((p.adp, pid) for pid, p in players.items()
                  if pid not in listed and p.adp is not None and p.position not in KDST)
    return {**listed, **{pid: last + n for n, (_, pid) in enumerate(tail, start=1)},
            **{pid: p.adp for pid, p in players.items() if p.position in KDST and p.adp is not None}}


def priced(data: SeasonData, picks: Mapping[int, float]) -> SeasonData:
    """`data` on `picks`: its players' ADP, or its league-scoring list for a season on the 2-QB list."""
    if data.adp_format == TWO_QB:
        return replace(data, scoring_adp=MappingProxyType(dict(picks)))

    def moved(p: PoolPlayer) -> PoolPlayer:
        new = picks.get(p.player_id)
        return p if new == p.adp else replace(p, adp=new, adp_stdev=None)
    return replace(data, players=MappingProxyType({pid: moved(p) for pid, p in data.players.items()}))


@lru_cache(maxsize=64)
def view(data: SeasonData) -> SeasonData:
    """The season as a dynasty league prices it (module docstring); `data` itself without a dynasty list."""
    if not data.dynasty_adp:
        return data
    source = replay_pool.source_of(data)
    if source is not data:                              # an as_of copy: cut the same week from the whole view
        return view(source).as_of(data.known_before)
    return priced(data, board(data.dynasty_adp, replay_superflex.one_qb(data).players))


def clear_cache() -> None:
    view.cache_clear()


replay_pool.EVICT_HOOKS.append(clear_cache)             # keyed on SeasonData: a dropped season must not stay alive
replay_pool.CLEAR_HOOKS.append(clear_cache)


def for_league(data: SeasonData, settings: Settings) -> SeasonData:
    """The season this league plays: the dynasty view for a dynasty league, `data` itself for any other."""
    return view(data) if settings.mode == "dynasty" else data
