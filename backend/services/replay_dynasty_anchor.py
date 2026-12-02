"""Replay League: a dynasty value anchored on what the dynasty market paid for him that August.

A dynasty league's live chart (the one-season chart x the age multiple, with the rookie floor: replay_dynasty_value)
moves as fast as this week's position rank: Kyle Pitts 548 -> 303 -> 862 -> 190 over 2021, Garrett Wilson 51 -> 304
-> 91 in 2022. The market does not reprice a 22-year-old on one game, so a dynasty value is

    value = anchor^(1 - w) x exp(mean)^w        (a blend of picks: log pick_value is linear in the pick)

- anchor (`anchors`, `anchor_of`): pick_value(his pick on the season's dynasty startup list, SeasonData.dynasty_adp).
  Superflex: the non-QBs as listed (their superflex value is the 1-QB one, as on the one-season chart); the listed
  QBs, in the list's order, each at the dynasty pick of the non-QB slot the season's 2-QB list puts its QB of the
  same rank in (`superflex_picks`: replay_superflex's own re-slotting with the QB order taken from the dynasty
  list, so a rookie the dynasty market ranks high is priced as the QB it ranks him). Checked against points over
  replacement summed over three seasons in a 12-team superflex league, 2018-2023: Spearman all 0.636, QB 0.559;
  the 2-QB one-season list's QB order on the dynasty board 0.628 / 0.573; the live value alone 0.641 / 0.547.
  Under 12 teams the list value is tapered as his preseason pick is (replay_league_size). A player the list lacks
  is anchored on `stand_in` (STAND_IN "mixed"): his preseason dynasty value (the age-lifted preseason one-season
  pick) or his preseason rookie floor, at least the value of the list's last pick, so a player with no preseason price
  is anchored too. Read off preseason prices that already price a preseason injury, it is made a healthy price first
  (replay_chart._healthy_stand_in), so the injury rule takes the injury once. A stand-in is a bound, not a market
  price (the list ended before him), so it is blended in chart points (`mix`): (1 - w) x anchor + w x exp(mean),
  which never holds a real breakout near a tiny anchor (Puka Nacua 2023, week 9: 123 under the first rule, 544 now;
  next August's list, aged back, 1132; Cordarrelle Patterson 2021, age 30 and unpriced in August: 416 -> 69). The
  rules were compared leave one season out on the players next August's list has
  (replay_dynasty_anchor_fit.stand_in_report, 157 of them; RMSE of the log value over every week): mixed 1.141, last
  season's list aged a year 1.220 (SeasonData does not carry it), the same anchor blended geometrically 1.254, no
  anchor 1.406, the first rule 1.464; pooled with the listed players 0.887 / 0.905 / 0.913 / 0.950 / 0.965. Two
  limits of that score: the sample is the players who made next August's list (the ones who faded off it have no
  target, and `mix` holds them a little higher than the geometric blend would), and mixed ranks them no better (mean
  Spearman 0.452 against 0.456). A season without a list (a simulated future) anchors everyone on his preseason value
  and blends geometrically, as before: no rule was scored there.
- mean (`smoothed`): the running mean of log live, moved SMOOTHING of the way to each week's value (a single week's
  live chart is noisy: the fit weighs a smoothed one higher and it predicts the market better). A frozen
  (injured) player's mean waits for his return.
- w (`weight`): full x s^power, s = week / (last regular week + 1): 0 at the draft (the user's rule: the August
  market alone), `full` with the whole season seen (replay_dynasty_anchor_fit, fitted on next August's dynasty list,
  the market's own verdict on a season).

Fitted 2018-2024 against the next year's list (756 player-seasons on both lists, ppr; aged a year through the age
curve; refitted December 2026 on the rookie pick curve of replay_picks_fit without the unlisted rookies): smoothing
0.5, power 0.2 (the smoothest path within POWER_TOLERANCE of the best), full QB 0.673, RB 0.721, WR 0.733, TE 0.658;
at weeks 0, 1, 2, 4, 8 and the end of an 18-week season QB 0 / 0.37 / 0.43 / 0.49 / 0.57 / 0.67, RB 0 / 0.40 / 0.46
/ 0.53 / 0.61 / 0.72, WR 0 / 0.41 / 0.47 / 0.54 / 0.62 / 0.73, TE 0 / 0.37 / 0.42 / 0.48 / 0.55 / 0.66. The evidence
wants a cliff: the week-1 model (preseason ranks made after the list) earns more than half the weight before any
game, so a curve with its start free jumps from 0 at the draft to it at week 1, and a ramp costs out-of-sample error
as it gets gentler; what is left of it shows as a step after the draft (Breece Hall 2023: 912 at the draft, 751 in
week 1). Leave-one-season-out RMSE of the log value (40 picks per unit), at the season's end: 0.782 against 0.956
for today's live chart and 1.005 for the anchor alone (QB 0.750, RB 0.810, WR 0.780, TE 0.750); mid-season 0.821;
over every week 0.826.

Applied in replay_chart.base_charts before the injury freeze, so a hurt player's frozen value (and the dynasty
injury rule's healthy value, replay_dynasty_value.injured) is the anchored one; one hurt before any game is frozen
at no less than his anchor (the live value of a player who never played this season prices only the injury), and at
the draft he is his anchor before the injury rule, as in week 1 (Jonathan Taylor, PUP in 2023: 359 at the draft and
886 in week 1, now 802 and 886: the vague report against the dated one). pre_chart is the anchor. A shock moves the
value by `sensitivity`; form_chart keeps the live evidence's size (moods and personas read it). Only a season marked `dynasty` reads any of it.

Fitted values: replay_dynasty_anchor.json (`python -m services.replay_dynasty_anchor --fit`, read-only on the
database, about 15 minutes; `held_out(season)` refits the weights without a season from the JSON's sums, the
smoothing and power kept).
"""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse  # noqa: E402
import json
import logging
import math
from collections.abc import Mapping
from contextlib import contextmanager
from functools import lru_cache
from types import MappingProxyType

from services import replay_pool, replay_superflex
from services.replay_adp_format import TWO_QB
from services.replay_pool import SKILL, SeasonData

log = logging.getLogger(__name__)

FIT_PATH = Path(__file__).with_name("replay_dynasty_anchor.json")


@lru_cache(maxsize=1)
def _file() -> Mapping:
    try:
        return json.loads(FIT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


_held: list[Mapping] = []       # held_out / unanchored: the fit in force instead of the file's


def _fitted() -> Mapping:
    return _held[-1] if _held else _file()


def weight(position: str, week: int, last_week: int) -> float:
    """0-1: how far this season's evidence has moved his dynasty value off the anchor by `week` (module docstring);
    1.0 (the live value alone) without the file."""
    from services.replay_dynasty_anchor_fit import weight_of

    fitted = _fitted()
    if "weights" not in fitted:
        return 1.0
    return weight_of(fitted["weights"], fitted["power"], position, week, last_week)


def smoothing() -> float:
    """0-1: the weight of this week's live value in the running (exponentially weighted) mean of its log; 1.0 (no
    smoothing) without the file."""
    return float(_fitted().get("smoothing", 1.0))


def smoothed(previous: float | None, live: float) -> float:
    """The running mean of log live through this week: `previous` (last week's, None before the first) moved
    `smoothing()` of the way to this week's."""
    from services.replay_dynasty_anchor_fit import MIN_LIVE

    now = math.log(max(MIN_LIVE, live))
    return now if previous is None else previous + smoothing() * (now - previous)


def blend(anchor: float, log_live: float, w: float) -> float:
    """anchor^(1 - w) x exp(log_live)^w; exp(log_live) itself without an anchor or at w = 1."""
    if anchor <= 0 or w >= 1:
        return math.exp(log_live)
    return math.exp((1 - w) * math.log(anchor) + w * log_live)


def mix(anchor: float, log_live: float, w: float) -> float:
    """(1 - w) x anchor + w x exp(log_live), in chart points: the blend for a stand-in anchor (STAND_IN "mixed").
    A stand-in is not a market price but a bound (the list ended before him), so a tiny one must not hold a real
    breakout down the way a geometric blend does: Puka Nacua 2023 at week 9, live 851, 190 -> 520."""
    return (1 - w) * anchor + w * math.exp(log_live)


def sensitivity(position: str, week: int, last_week: int) -> float:
    """d log(value) / d log(this week's live) for an anchored player: the weight x the smoothing (from week 2, when
    there is a running mean to move)."""
    # shortcut: exact for the geometric blend only; a stand-in under `mix` moves by this x live / value (twice as far
    # as it should when faded, 0.6 of it on a breakout, about 7% of his value at most, for that week's news only).
    # Carry his anchor and mean in the row and shock through `mix` if a stand-in's news shock ever has to be exact.
    return weight(position, week, last_week) * (smoothing() if week > 1 else 1.0)


# How a player the season's dynasty list lacks is anchored (`stand_in`) and blended, compared leave one season out
# by replay_dynasty_anchor_fit.stand_in_report (numbers in the module docstring): "mixed" (the "floored" anchor,
# blended in chart points by `mix`) scored best; "previous" (last season's list value aged a year, else "floored")
# next, but SeasonData does not carry last season's list.
STAND_IN_RULES = ("mixed", "previous", "floored", "none", "present")
STAND_IN = "mixed"                      # the "floored" anchor, blended by `mix`


def stand_in(pre: float, floor: float, last: float, previous: float = 0.0, rule: str = STAND_IN) -> float:
    """The anchor of a player the list lacks (0: none, the live value alone): `pre` his preseason dynasty value, `floor`
    his preseason rookie floor, `last` the value of the list's last pick (0 without a list), `previous` last season's
    list value aged a year (0 if not listed then)."""
    if rule == "none":
        return 0.0
    if rule == "present":
        return max(pre, floor)
    if rule == "previous" and previous > 0:
        return max(previous, floor)
    return max(pre, floor, last)        # "floored", and "mixed" (the same anchor, blended by `mix`)


def anchor_of(data: SeasonData, anchors: Mapping[int, float], player_id: int, priced: Mapping[int, float],
              picks: Mapping[int, float], pre: float) -> float:
    """His anchor in replay_chart.base_charts: his dynasty-list value (`anchors`), tapered like his preseason pick
    under 12 teams (`priced`: preseason picks on the sized curve, `picks` on the 12-team one); else the `stand_in` of
    `pre`, his preseason dynasty value with his rookie floor (0: no preseason price) and, for a skill player, the
    list's last pick. 0
    outside a dynasty season and without a fit (`unanchored`: the live value exactly as before the anchor)."""
    if not data.dynasty or "weights" not in _fitted():
        return 0.0
    from services.replay_chart import pick_value

    listed = anchors.get(player_id)
    if listed is None:                  # the fit's population is skill players: a K / DST keeps his preseason value
        skill = data.players[player_id].position in SKILL
        last = pick_value(max(data.dynasty_adp.values())) if data.dynasty_adp and skill else 0.0
        return stand_in(pre, 0.0, last)
    if player_id in priced and player_id in picks and priced[player_id] != picks[player_id]:
        listed *= pick_value(priced[player_id]) / pick_value(picks[player_id])
    return listed


def anchored(data: SeasonData, position: str, week: int, anchor: float, expert: float, model: float,
             previous: float | None, listed: bool = True) -> tuple[float, float, float, float | None]:
    """(expert, model, value / live, the running mean of log live) for replay_chart.base_charts: the expert and
    model parts scaled to anchor^(1 - w) x exp(mean)^w (`blend`), the mean moved from `previous` (last week's);
    unchanged, 1.0 and no mean without an anchor. `listed` False: the anchor is a stand-in, blended by `mix`
    under STAND_IN "mixed". value / live puts form_chart on the value's scale undamped: moods
    and personas read it as what his recent games say (replay_mood), whatever share of it the price takes."""
    if anchor <= 0:
        return expert, model, 1.0, None
    live = expert + model
    mean = smoothed(previous, live)
    w = weight(position, week, data.last_week)
    keep = smoothing() if previous is not None else 1.0
    if w >= 1 and keep >= 1:
        return expert, model, 1.0, mean
    value = mix(anchor, mean, w) if not listed and STAND_IN == "mixed" else blend(anchor, mean, w)
    if live <= 0:
        return value, 0.0, 0.0, mean
    return expert * value / live, model * value / live, value / live, mean


def _reset() -> None:
    from services import replay_values
    replay_values.clear_cache()         # cached charts were built on the other weights


@contextmanager
def held_out(season: int):
    """Inside: the weights fitted without `season` (from the JSON's cells). Not thread-safe: the eval CLIs only."""
    from services import replay_dynasty_anchor_fit as fit

    stored = _file()
    found = {p: {int(s): {int(w): c for w, c in weeks.items()} for s, weeks in by.items()}
             for p, by in stored.get("cells", {}).items()}
    last_weeks = {int(s): w for s, w in stored.get("last_weeks", {}).items()}
    power = stored.get("power", 1.0)
    _held.append({**stored, "weights": fit._shaped(found, last_weeks, power, season)} if found else {})
    _reset()
    try:
        yield
    finally:
        _held.pop()
        _reset()


@contextmanager
def unanchored():
    """Inside: every weight 1.0 and no smoothing, this week's live value alone (what the fit reads as "live"). Not
    thread-safe: CLIs only."""
    _held.append({})
    _reset()
    try:
        yield
    finally:
        _held.pop()
        _reset()


@lru_cache(maxsize=64)
def anchors(data: SeasonData, two_qb: bool) -> Mapping[int, float]:
    """{skill player on the season's dynasty list: anchor value} on the chart's 12-team scale (module docstring);
    empty outside a dynasty league or without a list. `data`: the season before its ADP moved to the dynasty
    board (replay_dynasty.redraft), the 2-QB list in `players` for a superflex league that has one."""
    from services.replay_chart import pick_value

    if not data.dynasty or not data.dynasty_adp:
        return MappingProxyType({})
    listed = {pid: pick for pid, pick in data.dynasty_adp.items()
              if pid in data.players and data.players[pid].position in SKILL}
    if two_qb:
        listed = {**listed, **superflex_picks(data, listed)}
    return MappingProxyType({pid: pick_value(pick) for pid, pick in listed.items()})


def superflex_picks(data: SeasonData, listed: Mapping[int, float]) -> dict[int, float]:
    """{listed QB: superflex dynasty pick}: QB n of the dynasty list at the dynasty pick of the non-QB slot of the
    season's 2-QB list's QB n (the fitted average slots without a 2-QB list), as replay_superflex.view places the
    one-season QBs."""
    position = {pid: data.players[pid].position for pid in listed}
    others = sorted(pick for pid, pick in listed.items() if position[pid] != "QB")
    qbs = sorted((pick, pid) for pid, pick in listed.items() if position[pid] == "QB")
    board = [(p.position, p.adp) for p in data.players.values() if p.adp is not None]
    own = replay_superflex.qb_slots(board)
    slots = (own if data.adp_format == TWO_QB
             else replay_superflex._extend(replay_superflex.fitted()[TWO_QB], own, len(qbs)))
    slots = replay_superflex._extend(slots, slots, len(qbs))     # a 2-QB list with fewer QBs than the dynasty one
    return {pid: replay_superflex.pick_of_slot(others, slot) for (_, pid), slot in zip(qbs, slots)}


def clear_cache() -> None:
    anchors.cache_clear()


replay_pool.EVICT_HOOKS.append(clear_cache)             # keyed on SeasonData: a dropped season must not stay alive


def main(argv: list[str] | None = None) -> None:
    from services import replay_dynasty_anchor_fit
    from services.replay_data import parse_seasons
    from services.replay_league_size import compact_json
    from services.replay_value_eval import DEFAULT_DB, read_only_copy

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fit", action="store_true", help="measure replay_dynasty_anchor.json from the stored lists")
    parser.add_argument("--seasons", default="2018-2024", help="seasons S (each read against S + 1's list)")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="the database, read through a read-only copy")
    args = parser.parse_args(argv)
    if not args.fit:
        parser.print_help()
        return
    with read_only_copy(args.db) as session:
        found = replay_dynasty_anchor_fit.fit(session, parse_seasons(args.seasons))
    FIT_PATH.write_text(compact_json(found), encoding="utf-8")
    _file.cache_clear()
    log.info("Wrote %s: smoothing %s (held-out error by smoothing %s), power %s, full weights %s",
             FIT_PATH.name, found["smoothing"], found["by_smoothing"], found["power"], found["weights"])
    log.info("Leave-one-season-out RMSE of the log value (fitted / smoothed live alone / anchor alone / today's live):")
    for mark, by_name in found["leave_one_out_rmse"].items():
        for name, by_key in (*by_name.items(), ("today", found["today_rmse"][mark])):
            log.info("  %-4s %-7s %s", mark, name, by_key)
    log.info("Stand-in rules for the players the list lacks (%s in force), leave one season out:", STAND_IN)
    for rule, by_group in found["stand_ins"].items():
        log.info("  %-9s %s", rule, by_group)


if __name__ == "__main__":
    main()
