"""Replay League: what a player's recent games say about the rest of his season, split into volume and the rest.

The trade chart's model rank moves a player's rate toward his recent real games (replay_chart.model_ppg). One box
score's touchdowns and yards per touch on an ordinary workload are mostly noise; his workload (pass attempts,
carries, targets) is information. So a game is read twice:

- volume: his expected points from that workload, `expected(data, player, week)` = the fitted points per pass
  attempt, carry and target at his position (`rates`, per scoring format: least squares through the origin over
  every 2018-2025 skill game);
- the volume surprise: his recent games' mean volume less the volume his rate implies (`baseline`: a line per
  position from rate to volume over the same games), so a receiver whose projection already prices nine targets
  is not "up" for getting nine;
- the efficiency surprise: his recent points less his recent volume.

model_ppg = ros_ppg + n / FORM_GAMES x (VOLUME x volume surprise + EFFICIENCY x efficiency surprise), both weights
per position fitted by least squares on the next weeks' points per game (`fit`, leave-season-out in the report),
the star adjustments of replay_chart on top. A window with a game that has no box line (an old simulated blob, a
trade-eval slice without workloads), and any league with custom key settings (its points are on its own rules, the
rates on the stock scorings'), reads the old form, FORM_WEIGHT of the points' gap. A game with no workload at all
(a return touchdown, a backup who never touched the ball) counts 0 expected points, as the fit counts it.

Fitted values: replay_form.json (`python -m services.replay_form --fit`, read-only on the database).
"""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse  # noqa: E402
import json
import logging
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from functools import lru_cache

import numpy as np

from services import replay_box
from services.replay_pool import SKILL, SeasonData

log = logging.getLogger(__name__)

FIT_PATH = Path(__file__).with_name("replay_form.json")
WORKLOAD = ("pass_att", "carries", "targets")
FIT_WEEKS = tuple(range(2, 15))        # W: the weeks whose values are fitted (games before W are the form)
TARGET_LAST = 17                       # the rest of the season: weeks W..TARGET_LAST
MIN_FUTURE = 3                         # games played from W on, to be fitted
FORM_GAMES = 5                         # replay_chart.FORM_GAMES: the window


@lru_cache(maxsize=1)
def _file() -> Mapping:
    try:
        return json.loads(FIT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _scoring(data: SeasonData) -> str:
    return data.scoring if data.scoring in _file().get("rates", {}) else "ppr"


def expected(data: SeasonData, player_id: int, week: int, position: str) -> float | None:
    """His expected points from that game's workload (0 for a game with no attempts, carries or targets, as the fit
    counts it); None without a box line, a fit, or a passing line whose attempts were never recorded (an old
    simulated blob: replay_box.recorded) or in a league with custom key settings (`data.rules`): its points are
    rescored on its rules while the rates are the stock scorings', so the chart reads the old, single-scale form.
    shortcut: custom rules keep the box-score form; upgrade by fitting rates per rule set."""
    if data.rules is not None:
        return None
    line = data.box.get((player_id, week))
    rates = _file().get("rates", {}).get(_scoring(data), {}).get(position)
    if line is None or rates is None or not replay_box.recorded(line):
        return None
    return sum(rates[key] * getattr(line, key) for key in WORKLOAD)


def weights(position: str) -> tuple[float, float] | None:
    """(VOLUME, EFFICIENCY) for the position; None without the file (the chart keeps its old form term)."""
    found = _file().get("weights", {}).get(position)
    return (found["volume"], found["efficiency"]) if found else None


def baseline(position: str, rate: float) -> float:
    """The mean workload (in expected points) a player of this rate gets."""
    a, b = _file()["baseline"][position]
    return a + b * rate


def surprises(position: str, rate: float, points: Sequence[float], volume: Sequence[float]) -> tuple[float, float]:
    """(volume surprise, efficiency surprise) of these games, points per game (module docstring)."""
    if not points:
        return 0.0, 0.0
    mean_points, mean_volume = sum(points) / len(points), sum(volume) / len(volume)
    return mean_volume - baseline(position, rate), mean_points - mean_volume


# ---------------- fit ----------------

def _games(data: SeasonData) -> list[tuple[str, int, int, float, dict]]:
    """(position, player, week, points, workload) for every skill game with a box line."""
    found = []
    for (pid, week), line in data.box.items():
        player = data.players.get(pid)
        if player is None or player.position not in SKILL or (pid, week) not in data.actual:
            continue
        found.append((player.position, pid, week, data.actual[(pid, week)],
                      {key: getattr(line, key) for key in WORKLOAD}))
    return found


def fit_rates(games: Sequence[tuple]) -> dict[str, dict[str, float]]:
    """{position: {workload: points each}} by least squares through the origin."""
    out = {}
    for position in SKILL:
        rows = [(g[4], g[3]) for g in games if g[0] == position]
        x = np.array([[w[key] for key in WORKLOAD] for w, _ in rows], dtype=float)
        y = np.array([p for _, p in rows], dtype=float)
        coef, *_ = np.linalg.lstsq(x, y, rcond=None)
        out[position] = {key: round(float(c), 4) for key, c in zip(WORKLOAD, coef)}
    return out


def samples(data: SeasonData, rates: Mapping[str, Mapping[str, float]]) -> list[dict]:
    """One row per (player, W in FIT_WEEKS) with a game before W and MIN_FUTURE games from W on: his ros_ppg and
    newest projection as the chart reads them, his last FORM_GAMES games' points and volume, and his points per
    game from W to TARGET_LAST."""
    from services.replay_rows import _priors, _recent, _ros_ppg

    priors = _priors(data)
    games: dict[int, list[tuple[int, float, float]]] = defaultdict(list)
    for position, pid, week, points, work in _games(data):
        games[pid].append((week, points, sum(rates[position][k] * work[k] for k in WORKLOAD)))
    out = []
    for pid, played in games.items():
        played.sort()
        position = data.players[pid].position
        for week in FIT_WEEKS:
            before = [g for g in played if g[0] < week][-FORM_GAMES:]
            after = [g[1] for g in played if week <= g[0] <= TARGET_LAST]
            if not before or len(after) < MIN_FUTURE:
                continue
            recent = _recent(data, pid, week)
            if not recent:
                continue
            out.append({"season": data.season, "position": position, "player_id": pid, "week": week,
                        "ros": _ros_ppg(recent, priors.get(pid, 0.0)), "latest": recent[0],
                        "points": [g[1] for g in before], "volume": [g[2] for g in before],
                        "future": sum(after) / len(after)})
    return out


def fit_baseline(rows: Sequence[Mapping]) -> dict[str, list[float]]:
    """{position: [a, b]}: mean recent volume = a + b x ros_ppg, least squares."""
    out = {}
    for position in SKILL:
        mine = [r for r in rows if r["position"] == position]
        x = np.array([[1.0, r["ros"]] for r in mine])
        y = np.array([sum(r["volume"]) / len(r["volume"]) for r in mine])
        coef, *_ = np.linalg.lstsq(x, y, rcond=None)
        out[position] = [round(float(c), 4) for c in coef]
    return out


def _design(rows: Sequence[Mapping], base: Mapping[str, Sequence[float]], latest: float) -> tuple:
    """(x, y): x = n / FORM_GAMES x (volume surprise, efficiency surprise), y = future - the role term's rate."""
    x, y = [], []
    for r in rows:
        a, b = base[r["position"]]
        n = len(r["points"]) / FORM_GAMES
        vol = sum(r["volume"]) / len(r["volume"])
        x.append([n * (vol - (a + b * r["ros"])), n * (sum(r["points"]) / len(r["points"]) - vol)])
        y.append(r["future"] - (r["ros"] + latest * (r["latest"] - r["ros"])))
    return np.array(x), np.array(y)


def fit_weights(rows: Sequence[Mapping], base: Mapping[str, Sequence[float]]) -> dict[str, dict[str, float]]:
    """{position: {"volume", "efficiency"}} by least squares (module docstring)."""
    from services.replay_role import LATEST_WEIGHT

    out = {}
    for position in SKILL:
        x, y = _design([r for r in rows if r["position"] == position], base, LATEST_WEIGHT)
        coef = _nonnegative(x, y)
        out[position] = {"volume": round(float(coef[0]), 3), "efficiency": round(float(coef[1]), 3)}
    return out


def _nonnegative(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Least squares with both weights at least 0 (a big game never lowers him: the user's rule; the QB efficiency
    weight fits slightly below 0, regression to the mean the projections already carry)."""
    coef, *_ = np.linalg.lstsq(x, y, rcond=None)
    if (coef >= 0).all():
        return coef
    best = np.zeros(2)
    for keep in (0, 1):
        column = x[:, keep]
        one = max(0.0, float(column @ y / (column @ column))) if column @ column else 0.0
        trial = np.zeros(2)
        trial[keep] = one
        if ((y - x @ trial) ** 2).sum() < ((y - x @ best) ** 2).sum():
            best = trial
    return best


def report(rows: Sequence[Mapping]) -> dict:
    """Leave-one-season-out RMSE of the next weeks' points per game: no form, the old form (FORM_WEIGHT on
    points), and the fitted volume / efficiency split; per position and over all (the star adjustments left out)."""
    from services.replay_chart import FORM_WEIGHT
    from services.replay_role import LATEST_WEIGHT

    sums: dict = defaultdict(lambda: [0.0, 0])
    for season in sorted({r["season"] for r in rows}):
        train = [r for r in rows if r["season"] != season]
        base = fit_baseline(train)
        fitted = fit_weights(train, base)
        for position in SKILL:
            test = [r for r in rows if r["season"] == season and r["position"] == position]
            if not test:
                continue
            x, y = _design(test, base, LATEST_WEIGHT)
            old = np.array([len(r["points"]) / FORM_GAMES * FORM_WEIGHT
                            * (sum(r["points"]) / len(r["points"]) - r["ros"]) for r in test])
            new = x @ np.array([fitted[position]["volume"], fitted[position]["efficiency"]])
            for name, guess in (("none", np.zeros(len(y))), ("old", old), ("fitted", new)):
                for key in (position, "all"):
                    cell = sums[(name, key)]
                    cell[0] += float(((y - guess) ** 2).sum())
                    cell[1] += len(y)
    return {name: {key: round(math.sqrt(s / n), 4) for (nm, key), (s, n) in sums.items() if nm == name}
            for name in ("none", "old", "fitted")}


def fit(session, seasons: Sequence[int]) -> dict:
    from services import replay_pool

    rates, rows = {}, []
    for scoring in ("ppr", "half", "std"):
        games = []
        for season in seasons:
            data = replay_pool.load_season_data(session, season, scoring)
            games += _games(data)
            if scoring == "ppr":
                rows.append(data)
        rates[scoring] = fit_rates(games)
        log.info("%s rates: %s", scoring, rates[scoring])
    found = [r for data in rows for r in samples(data, rates["ppr"])]
    replay_pool.clear_cache()
    base = fit_baseline(found)
    return {"seasons": list(seasons), "samples": len(found), "rates": rates, "baseline": base,
            "weights": fit_weights(found, base), "leave_one_out_rmse": report(found)}


def main(argv: list[str] | None = None) -> None:
    from services.replay_data import parse_seasons
    from services.replay_league_size import compact_json
    from services.replay_value_eval import DEFAULT_DB, read_only_copy

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fit", action="store_true", help="measure replay_form.json from the stored seasons")
    parser.add_argument("--seasons", default="2018-2025")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="the database, read through a read-only copy")
    args = parser.parse_args(argv)
    if not args.fit:
        parser.print_help()
        return
    with read_only_copy(args.db) as session:
        found = fit(session, parse_seasons(args.seasons))
    FIT_PATH.write_text(compact_json(found), encoding="utf-8")
    _file.cache_clear()
    log.info("Wrote %s from %d samples: weights %s", FIT_PATH.name, found["samples"], found["weights"])
    log.info("Leave-one-season-out RMSE of the next weeks' points a game: %s", found["leave_one_out_rmse"])


if __name__ == "__main__":
    main()
