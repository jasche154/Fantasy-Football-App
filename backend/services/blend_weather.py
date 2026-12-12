"""Wind on the outside projections in the weekly blend (ESPN, Sleeper and the experts).

    blend x (1 + share x (factor - 1)),   factor = 1 + WIND x PASS_SHARE[pos] x wind_over / 10

share is the ESPN, Sleeper and expert groups' part of the player's blend. Vegas props are bought within
two hours of kickoff, when the wind is known, and the model has its own wind term
(projection_factors), so neither is touched. wind_over is game_features.Conditions.wind_over: mph
above 10 outdoors, capped at 20, a forecast counting 70%. PASS_SHARE (projection_factors) puts
the same passing-game drop on QBs, WRs and TEs by how much of their scoring is throwing; RBs and
kickers get none here (kickers come from kdst_model only).

Why: ESPN's and Sleeper's pre-game projections, 2018-2025, ran high in windy games: actual minus
projected fell by about 8-16% per 10 mph over 10 for QBs, WRs and TEs (two to three standard
errors from zero, the same sign in most seasons), not for RBs. The 2026 ESPN and Yahoo expert
numbers lean the same way (a small sample). Fit: `python -m services.blend_weather --fit` least
squares of (actual - projection) on projection x [a level per position, PASS_SHARE x wind/10]
with nflverse's game-day wind, on the mean of the two sites; each season is left out in turn and
scored on all, windy (15+ mph) and calm player-games, saved in blend_weather.json.
"""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse  # noqa: E402
import json
import logging
from collections import defaultdict
from collections.abc import Mapping, Sequence
from functools import lru_cache

import numpy as np

from services.game_features import Conditions, conditions_for
from services.projection_factors import PASS_SHARE
from services.weekly_adjust import Step
from services.weight_learning import group_of

log = logging.getLogger(__name__)
PATH = Path(__file__).with_name("blend_weather.json")
OUTSIDE_GROUPS = ("espn", "sleeper", "experts")    # the fit is on ESPN and Sleeper; the experts lean the same way
FACTOR_FLOOR = 0.85             # never more than -15% on the outside sources; wind never raises a projection
POSITIONS = ("QB", "RB", "WR", "TE")
MIN_POINTS = 3.0                # projections below this are mostly noise in the fit
WINDY_MPH = 15.0                # windy enough to report and to show on a row
FREEZING_F = 32.0


@lru_cache(maxsize=1)
def coefficient() -> float:
    """The fitted passing-game drop per 10 mph over 10 (0 when there is no fit)."""
    try:
        return float(json.loads(PATH.read_text(encoding="utf-8"))["wind"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def factor(position: str | None, conditions: Conditions) -> float:
    effect = coefficient() * PASS_SHARE.get(position or "", 0.0) * conditions.wind_over / 10
    return min(1.0, max(FACTOR_FLOOR, 1.0 + effect))


def applied(position: str | None, conditions: Conditions, shares: Mapping[str, float]) -> float:
    """The multiplier for the whole blend: the factor on the ESPN and expert share only."""
    share = sum(v for source, v in shares.items() if group_of(source) in OUTSIDE_GROUPS)
    return 1.0 + share * (factor(position, conditions) - 1.0)


def with_step(steps: Sequence[Step], multiplier: float, conditions: Conditions) -> tuple[Step, ...]:
    """The explanation with a wind step after the source blend when the multiplier moved it."""
    if multiplier >= 0.995:
        return tuple(steps)
    kind = "forecast" if conditions.forecast else "game-day"
    step = Step("Wind", f"x{multiplier:.2f}",
                f"{conditions.wind:.0f} mph {kind} wind at kickoff. ESPN, Sleeper and the experts under-price wind "
                "in passing games (2018-2025), so their share of the blend is lowered; Vegas props already "
                "have it and the model has its own wind term.")
    at = next((i + 1 for i, s in enumerate(steps) if s.label == "Source blend"), len(steps))
    return (*steps[:at], step, *steps[at:])


def describe(conditions: Conditions) -> str | None:
    """Short conditions text for a row ('22 mph wind, 31°F'): 15+ mph wind or freezing, else None."""
    windy = (conditions.wind or 0.0) >= WINDY_MPH
    freezing = conditions.temp is not None and conditions.temp <= FREEZING_F
    if conditions.indoors or not (windy or freezing):
        return None
    parts = [f"{conditions.wind:.0f} mph wind" if conditions.wind is not None else "",
             f"{conditions.temp:.0f}°F" if conditions.temp is not None else ""]
    return ", ".join(p for p in parts if p) or None


# ---------------- fitting (offline) ----------------

def collect(session, seasons: Sequence[int]) -> list[dict]:
    """Player-weeks: the mean ESPN / Sleeper pre-game PPR projection, actual PPR points, game-day wind."""
    from sqlalchemy import select

    from database.models import NflGame, Player, PlayerStatsWeekly, ReplayProjection

    games = {g.game_id: g for g in session.scalars(select(NflGame).where(
        NflGame.season.in_(seasons), NflGame.game_type == "REG"))}
    positions = dict(session.execute(select(Player.id, Player.position).where(Player.position.in_(POSITIONS))).all())
    actual = {(s.season, s.week, s.player_id): (s.fantasy_points_ppr or 0.0, s.game_id)
              for s in session.scalars(select(PlayerStatsWeekly).where(PlayerStatsWeekly.season.in_(seasons)))}
    projected: dict[tuple, list[float]] = defaultdict(list)
    for r in session.scalars(select(ReplayProjection).where(ReplayProjection.season.in_(seasons))):
        if r.player_id in positions:
            projected[(r.season, r.week, r.player_id)].append(r.pts_ppr)
    rows = []
    for key, values in projected.items():
        points, game_id = actual.get(key, (None, None))
        game = games.get(game_id)
        conditions = conditions_for(game)
        if game is None or (not conditions.indoors and conditions.wind is None):
            continue
        proj = sum(values) / len(values)
        if proj >= MIN_POINTS:
            rows.append({"season": key[0], "pos": positions[key[2]], "proj": proj, "actual": points,
                         "wind": 0.0 if conditions.indoors else conditions.wind, "w": conditions.wind_over / 10})
    return rows


def _design(rows: list[dict], with_wind: bool) -> np.ndarray:
    x = np.zeros((len(rows), len(POSITIONS) + 1))
    for row, r in zip(x, rows):
        row[POSITIONS.index(r["pos"])] = 1.0
        row[-1] = PASS_SHARE.get(r["pos"], 0.0) * r["w"] if with_wind else 0.0
        row *= r["proj"]
    return x


def fit(rows: list[dict], with_wind: bool = True) -> np.ndarray:
    """[level per position..., shared wind] by least squares on actual - projection."""
    x, y = _design(rows, with_wind), np.array([r["actual"] - r["proj"] for r in rows])
    return np.linalg.lstsq(x, y, rcond=None)[0]


def leave_season_out(rows: list[dict]) -> dict:
    """Each season scored by fits on the others: RMSE without and with the wind term, by group."""
    errors = {False: np.zeros(len(rows)), True: np.zeros(len(rows))}
    seasons = np.array([r["season"] for r in rows])
    y = np.array([r["actual"] - r["proj"] for r in rows])
    for with_wind in (False, True):
        x = _design(rows, with_wind)
        for season in sorted(set(seasons)):
            train, test = seasons != season, seasons == season
            beta = fit([r for r, t in zip(rows, train) if t], with_wind)
            errors[with_wind][test] = y[test] - x[test] @ beta
    windy = np.array([r["wind"] >= WINDY_MPH for r in rows])
    passing = np.array([r["pos"] in PASS_SHARE for r in rows])
    report = {}
    for name, mask in (("all", passing), ("windy", passing & windy), ("calm", passing & ~windy),
                       *((pos, np.array([r["pos"] == pos for r in rows]) & windy) for pos in POSITIONS)):
        report[name] = {"n": int(mask.sum()),
                        "rmse_without": round(float(np.sqrt(np.mean(errors[False][mask] ** 2))), 4),
                        "rmse_with": round(float(np.sqrt(np.mean(errors[True][mask] ** 2))), 4)}
    return report


def main(argv: list[str] | None = None) -> None:
    from sqlalchemy.orm import Session

    from database.db import engine

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fit", action="store_true", help="refit and write blend_weather.json")
    parser.add_argument("--seasons", default="2018-2025", help="first-last, e.g. 2018-2025")
    args = parser.parse_args(argv)
    first, last = (int(s) for s in args.seasons.split("-"))
    with Session(engine) as session:
        rows = collect(session, list(range(first, last + 1)))
    report = leave_season_out(rows)
    for name, result in report.items():
        log.info("held out, %s: %s", name, result)
    wind = float(fit(rows)[-1])
    log.info("wind per 10 mph over 10 (x passing share): %.4f", wind)
    if args.fit:
        PATH.write_text(json.dumps({"seasons": [first, last], "wind": round(wind, 4), "pass_share": PASS_SHARE,
                                    "held_out": report}, indent=1), encoding="utf-8")
        coefficient.cache_clear()
        log.info("wrote %s", PATH)


if __name__ == "__main__":
    main()
