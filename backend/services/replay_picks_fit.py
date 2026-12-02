"""The rookie pick value curve (replay_picks.json): what dynasty startup drafts pay for the rookie taken at each pick.

FantasyFootballCalculator publishes, per season, a 12-team rookie-draft ADP list (meta type "Dynasty Rookie") and a
dynasty startup ADP list ("Dynasty"); both carry FFC's own `player_id`, so they join exactly. For each season the
rookie list's k-th player (by rookie ADP) is looked up on the startup list and his startup pick turned into chart
points (`replay_chart.pick_value`, the curve every trade value is on). A rookie the startup list leaves out is no
observation at his rank: FFC's startup lists are thin (2025's has 85 players and lacks 21 of the first 24 rookies,
2021's lacks Pitts at 1.02, 2023's Stroud at 1.07), so pricing him past the list's last pick, as the fit once did,
counted top rookies as worthless and dragged the curve down (1.02 307 instead of 355). The curve is the mean over
seasons by rookie rank (a season counts for the ranks it prices), made non-increasing (isotonic: a later pick is
never worth more). `leave_one_out` refits without each season and scores it on that season's listed rookies.
Measured leave-one-season-out on listed rookies (RMSE, chart points): skipping 119.0, past-the-end pricing 119.3,
skipping and also dropping the seasons whose list covers under half / two thirds / three quarters of the first 24
rookies 119.3 / 121.1 / 122.8; so every season is kept.
The drop from the 1.01 (708) to the 1.02 (355; 307 before the missing rookies were skipped, the curve the numbers
below were measured on) is signal, not noise: five of the seven classes paid 750-970 for their
1.01 (a blue-chip back taken in round 1 of startups), 2019 and 2020 about 330. A smooth power curve, A x pick^-b
(fitted b = 1.00, A = 703: 703, 352, 234, 117 at 1, 2, 3, 6), predicted held-out classes a little better
(leave-one-class-out RMSE 83.2 against 87.3 points, 144 against 153 over round 1) but was not adopted: it took the
pick round trip contender -> user -> rebuilder past one CPU's ceiling (+3.1% against 2%,
tests/test_replay_rebuild_chains.py), at PICK_LEAN 0.02 and 0.01 alike.

The raw lists are cached in backend/data/cache/ffc_rookie_dynasty.json (git-ignored), so a refit needs no network
(`--refresh` downloads them again). Run as `python -m services.replay_picks --fit`.
"""
import json
import logging
import math
from collections.abc import Mapping, Sequence
from pathlib import Path

from integrations.adp_history import FFC_URL, HistoryClient, HistoryError
from services.replay_chart import pick_value
from services.replay_league_size import compact_json

log = logging.getLogger(__name__)

CURVE_PATH = Path(__file__).with_name("replay_picks.json")
CACHE_PATH = Path(__file__).resolve().parents[1] / "data" / "cache" / "ffc_rookie_dynasty.json"
FIT_SEASONS = tuple(range(2018, 2026))
LISTS = {"rookie": "Dynasty Rookie", "dynasty": "Dynasty"}     # FFC path -> the meta type it must answer with
LEAGUE_TEAMS = 12
REPORT_PICKS = (1, 6, 12, 24, 36, 48)


def _fetch(client: HistoryClient, path: str, season: int) -> list[dict]:
    payload = client.get_json(f"FFC {path} ADP {season}", FFC_URL.format(format=path),
                              params={"teams": LEAGUE_TEAMS, "year": season})
    meta = payload.get("meta") if isinstance(payload, dict) else None
    if not isinstance(meta, dict) or meta.get("type") != LISTS[path] or not isinstance(payload.get("players"), list):
        raise HistoryError(f"FFC {path} ADP {season} is not a {LISTS[path]} list.")
    return [{"player_id": int(row["player_id"]), "adp": float(row["adp"])} for row in payload["players"]
            if isinstance(row, dict) and row.get("player_id") is not None and row.get("adp") is not None]


def lists(seasons: Sequence[int], refresh: bool = False) -> dict[str, dict[str, list[dict]]]:
    """{"rookie" | "dynasty": {season: [{player_id, adp}]}}, from the cache, downloading what it lacks."""
    cached = {} if refresh or not CACHE_PATH.exists() else json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    found = {path: dict(cached.get(path, {})) for path in LISTS}
    missing = [(path, s) for path in LISTS for s in seasons if str(s) not in found[path]]
    if missing:
        client = HistoryClient()
        try:
            for path, season in missing:
                found[path][str(season)] = _fetch(client, path, season)
        finally:
            client.close()
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(found), encoding="utf-8")
    return found


def season_values(rookies: Sequence[Mapping], startup: Sequence[Mapping]) -> list[float | None]:
    """Chart points of the rookie list's players in rookie ADP order, priced at their startup ADP; None for one the
    startup list leaves out (no observation at that rank)."""
    picks = {row["player_id"]: row["adp"] for row in startup}
    ordered = sorted(rookies, key=lambda row: (row["adp"], row["player_id"]))
    return [None if row["player_id"] not in picks else pick_value(picks[row["player_id"]]) for row in ordered]


def curve(per_season: Sequence[Sequence[float | None]]) -> list[float]:
    """The mean by rookie rank over the seasons that price it, made non-increasing by isotonic regression (pool
    adjacent violators, each rank weighted by the seasons that price it). A rank no season prices joins its
    neighbouring block."""
    blocks: list[list[float]] = []                       # [mean, weight, ranks pooled]
    unpriced = 0                                         # leading ranks no season prices, given to the first block
    for k in range(max(map(len, per_season), default=0)):
        listed = [values[k] for values in per_season if len(values) > k and values[k] is not None]
        if not listed:
            if blocks:
                blocks[-1][2] += 1.0
            else:
                unpriced += 1
            continue
        blocks.append([sum(listed) / len(listed), float(len(listed)), 1.0 + unpriced])
        unpriced = 0
        while len(blocks) > 1 and blocks[-2][0] < blocks[-1][0]:
            (m1, w1, n1), (m2, w2, n2) = blocks.pop(-2), blocks.pop()
            blocks.append([(m1 * w1 + m2 * w2) / (w1 + w2), w1 + w2, n1 + n2])
    return [mean for mean, _, count in blocks for _ in range(int(count))]


def at(points: Sequence[float], pick: float) -> float:
    """The curve at a (fractional, 1-based) rookie pick: linear between ranks, the last value past the end."""
    if not points:
        return 0.0
    x = min(max(pick, 1.0), float(len(points))) - 1.0
    low = int(x)
    high = min(low + 1, len(points) - 1)
    return points[low] + (x - low) * (points[high] - points[low])


def leave_one_out(per_season: Mapping[int, Sequence[float | None]]) -> dict[int, float]:
    """{season: RMSE (chart points) of the curve fitted without it, on its own priced (listed) rookies}."""
    errors = {}
    for season, values in per_season.items():
        fitted = curve([v for s, v in per_season.items() if s != season])
        squares = [(at(fitted, k) - v) ** 2 for k, v in enumerate(values, start=1) if v is not None]
        if squares:
            errors[season] = math.sqrt(sum(squares) / len(squares))
    return errors


def fit(seasons: Sequence[int] = FIT_SEASONS, refresh: bool = False) -> dict:
    raw = lists(seasons, refresh)
    per_season = {s: season_values(raw["rookie"][str(s)], raw["dynasty"][str(s)]) for s in seasons
                  if raw["rookie"].get(str(s)) and raw["dynasty"].get(str(s))}
    if not per_season:
        raise ValueError("No season has both FFC's rookie and dynasty lists: nothing written.")
    errors = leave_one_out(per_season)
    return {"seasons": sorted(per_season), "teams": LEAGUE_TEAMS,
            "leave_one_out_rmse": {str(s): round(e, 1) for s, e in sorted(errors.items())},
            "curve": [round(v, 1) for v in curve(list(per_season.values()))]}


def main(refresh: bool = False) -> None:
    found = fit(refresh=refresh)
    CURVE_PATH.write_text(compact_json(found), encoding="utf-8")
    points = found["curve"]
    log.info("Wrote %s from seasons %s", CURVE_PATH.name, found["seasons"])
    log.info("Pick values: %s", {k: round(at(points, k), 1) for k in REPORT_PICKS})
    errors = found["leave_one_out_rmse"]
    log.info("Leave-one-season-out RMSE: %s (mean %.1f)", errors, sum(errors.values()) / len(errors))
