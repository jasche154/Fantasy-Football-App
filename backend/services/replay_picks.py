"""Replay League rookie draft picks as trade assets (dynasty leagues only).

Each team owns one pick per round (`Settings.rookie_rounds`) in every future rookie draft. Picks of the next draft
(season `settings.season + 1`) and the TRADEABLE_YEARS - 1 after it can be traded like players. Only picks that
changed hands are stored: `State.pick_owners`, key "{season}:{round}:{original team id}" -> the owner now.

Wherever ids travel (Offer.give / Offer.get, request bodies) a pick is a NEGATIVE id, `pick_id(season, round,
team)`, read back by `parse`, so offers, the JSON codec and the routes keep their shape. Everything that walks an
offer's ids as players first takes them apart with `split`.

A pick's value (`value`, 0-1000 chart points) is the fitted curve (replay_picks.json, `replay_picks_fit`: what
dynasty startup drafts paid for the rookie taken at that rookie pick, 2018-2025) at the pick's overall place in
its draft: (round - 1) x teams + its slot. The next draft's slot is the one the standings so far imply (worst
record first; before any game, the middle of the round); a later draft's pick sits mid-round and loses
YEAR_DISCOUNT a year. The curve is by rookie taken, so a smaller league reads it at its own overall pick (a 1.06
in a 6-team league is the 6th rookie, its 2.01 the 7th); the chart's position taper (replay_league_size) is
left out because a pick has no position until it is used. Pure apart from the `--fit` CLI.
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

from services import replay_picks_fit, replay_state as rs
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


def seasons(settings: Settings) -> range:
    """The drafts whose picks can be traded now (none outside dynasty leagues)."""
    first = settings.season + 1
    return range(first, first + TRADEABLE_YEARS) if enabled(settings) else range(0)


def _key(pick: Pick3) -> str:
    return f"{pick.season}:{pick.round}:{pick.team}"


def owner(state: State, item_id: int) -> int:
    """The team that owns the pick now."""
    pick = parse(item_id)
    return state.pick_owners.get(_key(pick), pick.team)


def owned(state: State, settings: Settings, team_id: int) -> list[int]:
    """The team's tradeable picks, soonest draft and earliest round first ([] outside dynasty leagues)."""
    return [pid for season in seasons(settings) for round_ in range(1, settings.rookie_rounds + 1)
            for team in state.teams if owner(state, pid := pick_id(season, round_, team.id)) == team_id]


def transfer(state: State, item_id: int, to_team: int) -> State:
    """The state with the pick owned by `to_team` (back with its original team: no longer stored)."""
    pick = parse(item_id)
    owners = {key: team for key, team in state.pick_owners.items() if key != _key(pick)}
    return replace(state, pick_owners=owners if to_team == pick.team else {**owners, _key(pick): to_team})


def label(state: State, item_id: int) -> str:
    """"2027 round 1 (Team X)" for a team's own pick, "2027 round 1 (via Team X)" for one it got in a trade."""
    pick = parse(item_id)
    via = "via " if owner(state, item_id) != pick.team else ""
    return f"{pick.season} round {pick.round} ({via}{rs.team(state, pick.team).name})"


def labels(state: State, ids: Sequence[int]) -> list[str]:
    return [label(state, pid) for pid in ids]


def check(state: State, settings: Settings, team: rs.Team, ids: Sequence[int]) -> None:
    """ValueError unless every pick in `ids` can be traded by `team` now."""
    if not ids:
        return
    if not enabled(settings):
        raise ValueError("This league has no draft picks to trade: picks are traded in dynasty leagues only.")
    window = seasons(settings)
    for item_id in ids:
        pick = parse(item_id)
        if pick.season not in window:
            raise ValueError(f"Only picks of the {window[0]}-{window[-1]} rookie drafts can be traded.")
        if pick.round > settings.rookie_rounds or all(t.id != pick.team for t in state.teams):
            raise ValueError("There is no such pick in this league.")
        if owner(state, item_id) != team.id:
            raise ValueError(f"{team.name} doesn't own the {label(state, item_id)} pick.")


def slots(state: State, settings: Settings) -> dict[int, float]:
    """{team id: its place within each round of the next draft} as the standings imply now: worst record first;
    before any regular-season game, the middle of the round."""
    if not any(not result.playoff for result in state.results):
        return {team.id: (settings.teams + 1) / 2 for team in state.teams}
    return {row["team_id"]: float(settings.teams + 1 - row["rank"]) for row in rs.standings(state)}


@lru_cache(maxsize=1)
def curve() -> tuple[float, ...]:
    """Chart points by overall rookie pick (replay_picks.json)."""
    return tuple(json.loads(replay_picks_fit.CURVE_PATH.read_text(encoding="utf-8"))["curve"])


def value(state: State, settings: Settings, know, item_id: int) -> float:
    """The pick's worth on the 0-1000 trade chart (module docstring). Reads the standings so far, nothing later;
    `know` (the week's player values) is the signature every trade value shares and is not needed here."""
    return values(state, settings, (item_id,))[item_id]


def values(state: State, settings: Settings, ids: Sequence[int]) -> dict[int, float]:
    """{pick id: value} for several picks, the standings read once."""
    places = slots(state, settings) if ids else {}
    found = {}
    for item_id in ids:
        pick = parse(item_id)
        years = pick.season - (settings.season + 1)
        place = places[pick.team] if years == 0 else (settings.teams + 1) / 2
        overall = (pick.round - 1) * settings.teams + place
        found[item_id] = round(replay_picks_fit.at(curve(), overall) * YEAR_DISCOUNT ** max(years, 0), 1)
    return found


def owned_slots(state: State, settings: Settings,
                slots: Sequence[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    """The rookie draft's (round, original team) order for `settings.season` (the draft about to be held, after the
    rollover moved the season on) with each pick's team replaced by its owner now."""
    return tuple((round_, owner(state, pick_id(settings.season, round_, team))) for round_, team in slots)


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
