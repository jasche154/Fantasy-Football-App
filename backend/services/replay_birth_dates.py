"""nflverse birth dates and rookie seasons (nflreadpy.load_players: gsis_id, birth_date, rookie_season), cached on disk
for Replay League ages and the experience of players who were never drafted.

replay_data's prepare runs the "birth_dates" step (`load_birth_dates`), the only download; a season build reads the
cache alone (`cached_birth_dates`: none without a readable cache, never a download or an error), and
replay_readiness.data_version follows its modification time, as it follows the draft picks'. The file
(BIRTHS_CACHE, git-ignored) holds {"downloaded": date, "births": {gsis id: "YYYY-MM-DD"}, "rookie_seasons": {gsis id:
year}}. A download is final for a season from September 1 of its year (that year's rookies are in by then, as for the
draft picks), so the step is idempotent: it downloads again only when the cache predates the season's September 1, or
lacks the rookie seasons (a cache saved before they were kept: once), or with `force`.
"""
import json
import logging
import os
from datetime import date
from pathlib import Path

log = logging.getLogger(__name__)

BIRTHS_CACHE = Path(__file__).resolve().parent.parent / "data" / "cache" / "birth_dates.json"
SETTLED_MONTH = 9


def load_birth_dates(season: int, force: bool = False) -> dict:
    """The "birth_dates" step (module docstring); never raises."""
    cached = _cached()
    if (not force and cached and "rookie_seasons" in cached
            and date.fromisoformat(cached["downloaded"]) >= date(season, SETTLED_MONTH, 1)):
        return {"skipped": True, "players": len(cached["births"])}
    try:
        found = _download()
    except Exception as exc:                            # nflreadpy raises a mix of HTTP and parsing errors
        log.warning("birth dates %s: failed (%s)", season, type(exc).__name__)
        return {"errors": {"birth_dates": type(exc).__name__}}
    births, rookies = found.get("births", {}), found.get("rookie_seasons", {})
    BIRTHS_CACHE.parent.mkdir(parents=True, exist_ok=True)
    partial = BIRTHS_CACHE.with_suffix(f".{os.getpid()}.tmp")   # written whole, then swapped in
    partial.write_text(json.dumps({"downloaded": date.today().isoformat(), "births": births, "rookie_seasons": rookies}),
                       encoding="utf-8")
    os.replace(partial, BIRTHS_CACHE)
    return {"players": len(births)}


def cached_birth_dates() -> dict[str, date]:
    """{gsis id: birth date} from the cache alone; empty without a readable one."""
    found = {}
    for gsis, born in _cached().get("births", {}).items():
        try:
            found[gsis] = date.fromisoformat(born)
        except (TypeError, ValueError):
            continue                                    # one bad row costs that player his age, nothing more
    return found


def cached_rookie_seasons() -> dict[str, int]:
    """{gsis id: nflverse rookie_season (his first NFL season, drafted or not)} from the cache alone; empty without."""
    found = {}
    for gsis, year in (_cached().get("rookie_seasons") or {}).items():
        if isinstance(year, int):
            found[gsis] = year
    return found


def age_on(born: date, season: int) -> int:
    """Whole years on September 1 of `season`."""
    start = date(season, SETTLED_MONTH, 1)
    return start.year - born.year - ((start.month, start.day) < (born.month, born.day))


def _download() -> dict[str, dict]:
    """{"births": {gsis id: "YYYY-MM-DD"}, "rookie_seasons": {gsis id: year}} from one nflverse players file."""
    import nflreadpy as nfl

    rows = nfl.load_players().select(["gsis_id", "birth_date", "rookie_season"]).to_dicts()
    return {"births": {row["gsis_id"]: row["birth_date"] for row in rows if row["gsis_id"] and row["birth_date"]},
            "rookie_seasons": {row["gsis_id"]: int(row["rookie_season"]) for row in rows
                               if row["gsis_id"] and row["rookie_season"]}}


def _cached() -> dict:
    try:
        cached = json.loads(BIRTHS_CACHE.read_text(encoding="utf-8"))
        date.fromisoformat(cached["downloaded"])
        if isinstance(cached["births"], dict):
            return cached
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    log.info("%s is unreadable or the wrong shape: no ages until the next prepare", BIRTHS_CACHE.name)
    return {}
