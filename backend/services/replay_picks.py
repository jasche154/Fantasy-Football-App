"""Replay League rookie draft picks as trade assets (dynasty leagues only).

Each team owns one pick per round (`Settings.rookie_rounds`) in every future rookie draft. Picks of the next draft
(season `settings.season + 1`) and the TRADEABLE_YEARS - 1 after it can be traded like players. Only picks that
changed hands are stored: `State.pick_owners`, key "{season}:{round}:{original team id}" -> the owner now.

Wherever ids travel (Offer.give / Offer.get, request bodies) a pick is a NEGATIVE id, `pick_id(season, round,
team)`, read back by `parse`, so offers, the JSON codec and the routes keep their shape. Everything that walks an
offer's ids as players first takes them apart with `split`.

A pick's value (`value`, 0-1000 chart points) is the fitted curve (replay_picks.json, `replay_picks_fit`: what
dynasty startup drafts paid for the rookie taken at that rookie pick, 2018-2025) at the pick's overall place in
its draft: (round - 1) x teams + its slot. The next draft's pick is the curve's price averaged over the slots it may
still fall in (`replay_pick_odds.slot_odds`: the record so far, the games left against each team's projected
strength, the bracket, the lottery), so in August a stacked team's first is cheap and a weak team's dear, one result
moves it as much as one game in fourteen does, and at the end of the season it is the price of its place in
`replay_offseason.rookie_slots`. The average of the prices, not the price of the average slot: the curve is convex,
so the price of the average slot would sit below the fair price early and every pick would gain as the season
settled (12 even firsts are worth 1608 at the middle slot, 2331 once placed), a drift anyone could buy into. A later
draft's pick is any slot alike and loses YEAR_DISCOUNT a year. The curve is by rookie taken, so a smaller league
reads it at its own overall pick (a 1.06 in a 6-team league is the 6th rookie, its 2.01 the 7th); the chart's
position taper (replay_league_size) is left out because a pick has no position until it is used. Pure apart from the `--fit` CLI.

During a rookie draft (`replay_state.rookie_draft`; `settings.season` is already the season being drafted) the
window is that draft's picks not yet made, then the two drafts after it. The draft's order lives in `State.slots` as
(round, ORIGINAL team) and `replay_draft` asks `slot_owner` for the team making each pick, so ownership stays live:
a pick traded mid-draft moves by `pick_owners` alone. A pick of the running draft is valued at its exact overall
place (`draft_place`) and labelled by it ("2027 pick 1.03"); once the draft is over its season's keys are dropped
(`forget`).
"""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse  # noqa: E402
import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import replace
from functools import lru_cache
from typing import NamedTuple

from services import replay_pick_odds, replay_picks_fit, replay_state as rs
from services.replay_state import Settings, State

log = logging.getLogger(__name__)

TRADEABLE_YEARS = 3             # the next rookie draft and the two after it
# Hand-set, a deliberate exception to "fitted, not hand-set": no market prices a pick one or two drafts away
# separately from the next one, so there is nothing to fit it on. 0.8 a year is the dynasty community's usual
# "a future first is worth about a late first" rule of thumb.
YEAR_DISCOUNT = 0.8
_SEASON, _ROUND = 10_000, 100   # the packing: -(season x 10000 + round x 100 + team)


class Pick3(NamedTuple):
    season: int
    round: int
    team: int                   # the original owner: the team whose standings place the pick


def pick_id(season: int, round_: int, team: int) -> int:
    """The negative id that stands for this pick wherever a player id could."""
    return -(season * _SEASON + round_ * _ROUND + team)


def parse(item_id: int) -> Pick3:
    """(season, round, original team) of a pick id; ValueError for anything else."""
    if item_id >= 0:
        raise ValueError("That is a player, not a draft pick.")
    packed = -item_id
    found = Pick3(packed // _SEASON, packed % _SEASON // _ROUND, packed % _ROUND)
    if found.round < 1 or found.team < 1:
        raise ValueError("That is not a draft pick.")
    return found


def split(ids: Iterable[int]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """(player ids, pick ids), each in the order given: the one way to take an offer's ids apart."""
    ids = tuple(ids)
    return tuple(i for i in ids if i >= 0), tuple(i for i in ids if i < 0)


def players(ids: Iterable[int]) -> tuple[int, ...]:
    return split(ids)[0]


def enabled(settings: Settings) -> bool:
    return settings.mode == "dynasty"


def seasons(settings: Settings, state: State | None = None) -> range:
    """The drafts whose picks can be traded now (none outside dynasty leagues): from the next one, or from the
    rookie draft running in `state`."""
    first = settings.season + (0 if state is not None and rs.rookie_draft(state) else 1)
    return range(first, first + TRADEABLE_YEARS) if enabled(settings) else range(0)


def draft_season(state: State) -> int | None:
    """The season whose rookie draft is running now (the one after the last finished season), else None."""
    return state.history[-1].season + 1 if rs.rookie_draft(state) and state.history else None


def draft_place(state: State, item_id: int) -> int | None:
    """The pick's 1-based overall place in the rookie draft running now; None when it is not one of its picks."""
    pick = parse(item_id)
    if pick.season != draft_season(state) or (pick.round, pick.team) not in state.slots:
        return None
    return state.slots.index((pick.round, pick.team)) + 1


def slot_owner(state: State, round_: int, team: int) -> int:
    """The team making the running rookie draft's (round, original team) pick: its owner now."""
    season = draft_season(state)
    return team if season is None else owner(state, pick_id(season, round_, team))


def forget(state: State, season: int) -> State:
    """The state without the stored owners of `season`'s picks (its draft is over)."""
    return replace(state, pick_owners={key: team for key, team in state.pick_owners.items()
                                       if not key.startswith(f"{season}:")})


def _key(pick: Pick3) -> str:
    return f"{pick.season}:{pick.round}:{pick.team}"


def owner(state: State, item_id: int) -> int:
    """The team that owns the pick now."""
    pick = parse(item_id)
    return state.pick_owners.get(_key(pick), pick.team)


def owned(state: State, settings: Settings, team_id: int) -> list[int]:
    """The team's tradeable picks, soonest draft and earliest pick first ([] outside dynasty leagues): the running
    rookie draft's in its order from the pick on the clock, then by round and original team."""
    window = seasons(settings, state)
    running = draft_season(state) in window
    now = [pick_id(window[0], round_, team) for round_, team in state.slots[len(state.picks):]] if running else []
    later = [pick_id(season, round_, team.id) for season in window[1 if running else 0:]
             for round_ in range(1, settings.rookie_rounds + 1) for team in state.teams]
    return [pid for pid in (*now, *later) if owner(state, pid) == team_id]


def transfer(state: State, item_id: int, to_team: int) -> State:
    """The state with the pick owned by `to_team` (back with its original team: no longer stored)."""
    pick = parse(item_id)
    owners = {key: team for key, team in state.pick_owners.items() if key != _key(pick)}
    return replace(state, pick_owners=owners if to_team == pick.team else {**owners, _key(pick): to_team})


def label(state: State, item_id: int) -> str:
    """"2027 round 1 (Team X)" for a team's own pick, "2027 round 1 (via Team X)" for one it got in a trade; a pick
    of the running rookie draft by its round and pick number, "2027 pick 1.03 (Team X)"."""
    pick, place = parse(item_id), draft_place(state, item_id)
    via = "via " if owner(state, item_id) != pick.team else ""
    which = f"pick {pick.round}.{place - (pick.round - 1) * len(state.teams):02d}" if place else f"round {pick.round}"
    return f"{pick.season} {which} ({via}{rs.team(state, pick.team).name})"


def labels(state: State, ids: Sequence[int]) -> list[str]:
    return [label(state, pid) for pid in ids]


def check(state: State, settings: Settings, team: rs.Team, ids: Sequence[int]) -> None:
    """ValueError unless every pick in `ids` can be traded by `team` now."""
    if not ids:
        return
    if not enabled(settings):
        raise ValueError("This league has no draft picks to trade: picks are traded in dynasty leagues only.")
    window = seasons(settings, state)
    for item_id in ids:
        pick = parse(item_id)
        if pick.season not in window:
            raise ValueError(f"Only picks of the {window[0]}-{window[-1]} rookie drafts can be traded.")
        if pick.round > settings.rookie_rounds or all(t.id != pick.team for t in state.teams):
            raise ValueError("There is no such pick in this league.")
        if pick.season == draft_season(state):
            place = draft_place(state, item_id)
            if place is None:
                raise ValueError(f"The {pick.season} rookie draft has no such pick: it ran out of rookies first.")
            if place <= len(state.picks):
                raise ValueError(f"The {label(state, item_id)} pick has been made already.")
        if owner(state, item_id) != team.id:
            raise ValueError(f"{team.name} doesn't own the {label(state, item_id)} pick.")


def slots(state: State, settings: Settings, know=None) -> dict[int, float]:
    """{team id: its expected place within each round of the next draft} (`replay_pick_odds.slot_odds`): from the
    teams' projected strength (with `know`; else the middle of the round) before any game, the place itself once
    the order is known."""
    return {team: sum(slot * p for slot, p in enumerate(odds, start=1))
            for team, odds in replay_pick_odds.slot_odds(state, settings, know).items()}


def _expected(odds: Sequence[float], round_: int, teams: int) -> float:
    """The curve's price averaged over the slots the pick may fall in (not the price of the average slot: the curve
    is convex, so that would sit below the fair price early and rise as the season settles)."""
    return sum(p * replay_picks_fit.at(curve(), (round_ - 1) * teams + slot) for slot, p in enumerate(odds, start=1))


@lru_cache(maxsize=1)
def curve() -> tuple[float, ...]:
    """Chart points by overall rookie pick (replay_picks.json)."""
    return tuple(json.loads(replay_picks_fit.CURVE_PATH.read_text(encoding="utf-8"))["curve"])


def value(state: State, settings: Settings, know, item_id: int) -> float:
    """The pick's worth on the 0-1000 trade chart (module docstring). Reads the results so far, nothing later, and
    `know` (the week's player values) for the teams' projected strength; None plays the games left as coin flips."""
    return values(state, settings, (item_id,), know)[item_id]


def _rookies_left(state: State, know) -> list[float]:
    """Chart values of the rookies still on the board, best first (public: everyone sees the board)."""
    taken = rs.rostered(state)
    return sorted((value.chart for pid, value in know.by_id.items()
                   if know.experience.get(pid) == 0 and pid not in taken), reverse=True)


def values(state: State, settings: Settings, ids: Sequence[int], know=None) -> dict[int, float]:
    """{pick id: value} for several picks, the standings read once; a pick of the running rookie draft at its own
    overall place, and (with `know`) never above the rookie it can still become: the k-th pick from now takes at
    best the k-th best rookie left, so once the good ones are gone a pick is not sold at the curve's price."""
    odds = replay_pick_odds.slot_odds(state, settings, know) if ids else {}
    even = (1.0 / settings.teams,) * settings.teams                  # a later draft: any slot alike
    left: list[float] | None = None
    found = {}
    first = settings.season + (0 if rs.rookie_draft(state) else 1)     # seasons()[0]: next year's loses a year mid-draft
    for item_id in ids:
        pick, now = parse(item_id), draft_place(state, item_id)
        years = pick.season - first
        if now is not None:
            price = replay_picks_fit.at(curve(), now)
        else:                                       # slot_odds is the next season's draft's, running draft or not
            next_draft = pick.season == settings.season + 1
            price = _expected(odds[pick.team] if next_draft else even, pick.round, settings.teams)
        found[item_id] = round(price * YEAR_DISCOUNT ** max(years, 0), 1)
        if now is not None and know is not None:
            left = _rookies_left(state, know) if left is None else left
            ahead = now - len(state.picks)                      # 1 = the pick on the clock
            found[item_id] = min(found[item_id], round(left[ahead - 1], 1) if 0 < ahead <= len(left) else 0.0)
    return found


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fit", action="store_true", help="measure replay_picks.json (FFC lists, cached)")
    parser.add_argument("--refresh", action="store_true", help="download the FFC lists again")
    args = parser.parse_args(argv)
    if not args.fit:
        parser.print_help()
        return
    replay_picks_fit.main(args.refresh)
    curve.cache_clear()


if __name__ == "__main__":
    main()
