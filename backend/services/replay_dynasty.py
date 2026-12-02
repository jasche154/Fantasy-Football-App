"""Replay League: the season as a dynasty league prices it.

A dynasty league keeps its players for good. `view(data)` marks the season `dynasty` (the chart then pays for age
and draft capital: replay_dynasty_value) and, when the season has a dynasty startup list (SeasonData.dynasty_adp,
FantasyFootballCalculator's), moves its ADP onto that board, which the CPU draft and the ADP column read:

- every player that list names takes its pick. FFC's lists are thin (a player its mock drafts took too rarely is
  left out: 2021's names 142 players and lacks Kyle Pitts, 2025's names 85 and lacks Puka Nacua), so a player it lacks
  is placed where the dynasty market puts a player of his one-season pick and age (`stand_in`): his pick on the
  league-scoring 1-QB list (replay_superflex.one_qb) as chart points (replay_chart.pick_value), times the fitted
  dynasty age multiple the same way the chart lifts it (replay_dynasty_age.saturated / multiplier), read back as a
  pick (replay_chart.chart_pick); an unknown age keeps his one-season pick. That ratio is fitted on the same lists
  against the same one-season lists, so the stand-in is the list's own rule, not a correction of it. Kickers and
  defenses keep their redraft pick (replay_chart.slot_curve floors them at KDST_FIRST_PICK as on any board). A moved
  player's ADP spread is dropped (the draft's own spread by pick stands in: replay_draft).
- superflex: a season on the 2-QB list keeps it in `players` and gets the dynasty board as its league-scoring
  list (`scoring_adp`), so replay_superflex.view places each QB at the dynasty pick of the non-QB slot the 2-QB
  list puts its QB of the same rank in: the QBs' 2-QB ADPs are first handed out again in dynasty board order
  (`_qbs_reordered`), so the board's QB order is the dynasty market's, as the anchor's
  (replay_dynasty_anchor.superflex_picks), not the 2-QB redraft list's.
- no dynasty list (a season FFC has none for, the live season, a simulated future): the season itself, marked.

The trade chart does not read the board: `redraft(view)` hands replay_freeze.chart_view the season before the move
(still marked), so the live dynasty value is the one-season chart x what the dynasty market pays for his age
(replay_dynasty_age) with the rookie floor, the same formula with or without a list; the list itself is the anchor
that live value is blended with (replay_dynasty_anchor: his dynasty pick's value, or his preseason dynasty value
when the list lacks him). The numbers below are the live value's, before the anchor. Measured
(`python -m services.replay_chart_eval --dynasty`, the age curve fitted without the season scored): Spearman with
real points over replacement summed over seasons S..S+2, mean of 2018-2023 (the six with three to sum): 0.622 against
0.602 for the old board-priced chart and 0.578 for the one-season chart; QB 0.597 (one-season 0.576, board 0.564),
RB 0.657, WR 0.651, TE 0.561 (0.545, 0.505), first- and second-year players 0.486 (0.464). Over all eight seasons
0.617 (0.603, 0.585), QB 0.548 against 0.549: 2024 (two seasons to sum) is the one that loses.

Cached per season object; `view(data.as_of(w))` is `view(data).as_of(w)`, so a view's as_of copies are the
season's own. `for_league` is the one place a league's season passes through on its way to the engine and the
views.
"""
from collections.abc import Mapping
from dataclasses import replace
from functools import lru_cache
from types import MappingProxyType
from weakref import WeakKeyDictionary

from services import replay_chart, replay_dynasty_age, replay_pool, replay_superflex
from services.replay_adp_format import TWO_QB
from services.replay_pool import PoolPlayer, SeasonData
from services.replay_state import Settings

KDST = ("K", "DST")


def stand_in(player: PoolPlayer, age: int | None) -> float:
    """The dynasty pick of a player the list lacks (module docstring); his one-season pick for an unknown age."""
    share = replay_chart.pick_value(player.adp) / replay_chart.CHART_MAX
    lifted = replay_dynasty_age.saturated(share, replay_dynasty_age.multiplier(player.position, age))
    return round(replay_chart.chart_pick(lifted * replay_chart.CHART_MAX), 1) if lifted > 0 else player.adp


def board(dynasty: Mapping[int, float], players: Mapping[int, PoolPlayer],
          ages: Mapping[int, int] | None = None) -> dict[int, float]:
    """{player: dynasty pick} for `players` on their redraft list, `ages` their ages (module docstring)."""
    ages = ages or {}
    listed = {pid: adp for pid, adp in dynasty.items() if pid in players and players[pid].position not in KDST}
    return {**listed, **{pid: stand_in(p, ages.get(pid)) for pid, p in players.items()
                         if pid not in listed and p.adp is not None and p.position not in KDST},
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
    """The season as a dynasty league prices it (module docstring): marked `dynasty` (the chart pays for age and
    draft capital, replay_dynasty_value), on the dynasty board when the season has a list."""
    source = replay_pool.source_of(data)
    if source is not data:                              # an as_of copy: cut the same week from the whole view
        return view(source).as_of(data.known_before)
    marked = replace(data, dynasty=True)
    if not data.dynasty_adp:
        return marked
    picks = board(data.dynasty_adp, replay_superflex.one_qb(data).players, data.age)
    moved = priced(_qbs_reordered(marked, picks) if data.adp_format == TWO_QB else marked, picks)
    _REDRAFT[moved] = marked
    return moved


def _qbs_reordered(data: SeasonData, picks: Mapping[int, float]) -> SeasonData:
    """A 2-QB season with its QBs' 2-QB ADPs handed out again in dynasty board order (`picks`, stand-ins included;
    a QB the board lacks after those, in his 2-QB order): the same QB slots, so replay_superflex.view puts QB n of
    the dynasty board where replay_dynasty_anchor.superflex_picks prices him. A moved QB's spread is dropped."""
    qbs = [p for p in data.players.values() if p.position == "QB" and p.adp is not None]
    order = sorted(qbs, key=lambda p: (picks.get(p.player_id, float("inf")), p.adp, p.player_id))
    new = dict(zip((p.player_id for p in order), sorted(p.adp for p in qbs)))

    def moved(p: PoolPlayer) -> PoolPlayer:
        adp = new.get(p.player_id, p.adp)
        return p if adp == p.adp else replace(p, adp=adp, adp_stdev=None)
    return replace(data, players=MappingProxyType({pid: moved(p) for pid, p in data.players.items()}))


def redraft(data: SeasonData) -> SeasonData:
    """The season a dynasty view's chart values are read on: the view (or its as_of copy) before its ADP moved to
    the dynasty board, still marked `dynasty`; `data` itself for anything else (module docstring)."""
    source = replay_pool.source_of(data)
    raw = _REDRAFT.get(source)
    if raw is None or source is data:
        return raw or data
    found = _CUTS.get(data)
    if found is None:           # the cut's own players (the board's ADP may keep one the redraft cut would drop)
        found = _CUTS[data] = _restored(data, raw)
    return found


def _restored(cut: SeasonData, raw: SeasonData) -> SeasonData:
    """An as_of copy of a moved view with the redraft ADP back (None for a player the redraft list lacks)."""
    def back(p: PoolPlayer) -> PoolPlayer:
        old = raw.players.get(p.player_id)
        adp, spread = (old.adp, old.adp_stdev) if old is not None else (None, None)
        return p if (p.adp, p.adp_stdev) == (adp, spread) else replace(p, adp=adp, adp_stdev=spread)
    return replace(cut, players=MappingProxyType({pid: back(p) for pid, p in cut.players.items()}),
                   scoring_adp=raw.scoring_adp)


def follow(moved: SeasonData, changed: SeasonData, change) -> SeasonData:
    """`changed`, a copy of `moved` with the same ADP (players added: replay_offseason.with_carried), keeps a
    redraft season: `change` of the moved view's. Without it the chart would read the copy's board ADP as the
    one-season list and pay for age twice."""
    raw = _REDRAFT.get(moved)
    if raw is not None:
        _REDRAFT[changed] = change(raw)
    return changed


_REDRAFT: WeakKeyDictionary = WeakKeyDictionary()       # moved view -> the marked season before the move
_CUTS: WeakKeyDictionary = WeakKeyDictionary()          # a moved view's as_of copy -> it with the redraft ADP back


def clear_cache() -> None:
    view.cache_clear()


replay_pool.EVICT_HOOKS.append(clear_cache)             # keyed on SeasonData: a dropped season must not stay alive
replay_pool.CLEAR_HOOKS.append(clear_cache)


def for_league(data: SeasonData, settings: Settings) -> SeasonData:
    """The season this league plays: the dynasty view for a dynasty league, `data` itself for any other."""
    return view(data) if settings.mode == "dynasty" else data
