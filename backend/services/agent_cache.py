"""Ask AI answer cache: the same conversation on unchanged data spends no second LLM call.

Free AI tiers allow a few requests a minute (Groq) or a day (Gemini), so asking the same question
twice (a reload, a second tab, "ask again" by habit) should not use one up. The key is the whole
conversation (normalized like `agent_direct.normalize`), the league, the remembered facts and a
cheap data stamp that moves whenever an answer could: a stats load, new weekly source rows,
player status / injury refreshes, a Yahoo roster re-sync, learned weights, game forecasts and the
model files' hash. In memory only (a restart empties it), a bounded LRU.

Only clean answers are kept: a finished answer, every name and number matched to the data, and
only read-only tools (every registered tool but `remember`; tests/test_tool_safety.py keeps it so).
"""
import logging
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from threading import Lock

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database.models import (DataLoad, GameForecast, InjuryNews, InjuryReport, LearnedWeights, League,
                             PlayerStatsWeekly, PlayerStatus, Roster, Team, WeeklySourceProjection)
from services.agent import AgentReply, clean_memory
from services.agent_direct import normalize
from services.rankings_store import model_version
from tools.definitions import TOOLS

log = logging.getLogger(__name__)
MAX_ENTRIES = 48
# shortcut: kickoffs and game locks pass without any table changing, so an entry also expires after
# this long; key on the schedule's next kickoff if a stale lock ever shows up inside the window.
TTL_SECONDS = 15 * 60
NOT_CACHEABLE_TOOLS = frozenset({"remember"})     # keeps a fact: the reply depends on more than the question

_cache: "OrderedDict[tuple, tuple[float, AgentReply]]" = OrderedDict()
_lock = Lock()
clock: Callable[[], float] = time.monotonic       # tests replace it


def _max(column) -> object:
    return select(func.max(column)).scalar_subquery()


def _latest_week_sources() -> tuple:
    """Latest week's source rows (fetched_at, count), through the (season, week) index: a refresh replaces a
    week's rows, maybe reusing the same ids, and fetched_at over the whole table is a 30 ms scan."""
    wsp = WeeklySourceProjection
    season = select(func.max(wsp.season)).scalar_subquery()
    week = select(func.max(wsp.week)).where(wsp.season == season).scalar_subquery()
    latest = (wsp.season == season) & (wsp.week == week)
    return (select(func.max(wsp.fetched_at)).where(latest).scalar_subquery(),
            select(func.count(wsp.id)).where(latest).scalar_subquery())


def data_version(session: Session) -> tuple | None:
    """Indexed max/count reads (10-20 ms on a full season) that change whenever an answer could;
    None when a table is missing."""
    try:
        row = session.execute(select(
            _max(DataLoad.id), _max(PlayerStatsWeekly.id),
            _max(WeeklySourceProjection.id), *_latest_week_sources(),
            _max(PlayerStatus.fetched_at), _max(InjuryNews.checked_at),
            _max(InjuryReport.id), select(func.count(InjuryReport.id)).scalar_subquery(),
            _max(LearnedWeights.id), select(func.count(LearnedWeights.id)).scalar_subquery(),
            _max(GameForecast.fetched_at), _max(League.id), _max(Team.id),
            # Count, max id and player-id sum: a re-sync rewrites a week's rosters, reusing row ids.
            select(func.count(Roster.id)).scalar_subquery(), _max(Roster.id),
            select(func.sum(Roster.player_id)).scalar_subquery(),
        )).one()
        rules = session.scalars(select(League.scoring_settings).order_by(League.id)).all()   # a few rows
    except SQLAlchemyError as exc:
        log.warning("Ask AI answer cache skipped: %s", type(exc).__name__)
        session.rollback()                # leave the request's session usable for the tools
        return None
    return (str(session.get_bind().url), model_version(), *(str(v) for v in row), hash(tuple(rules)))


def cache_key(session: Session, history: Sequence[dict], memory: Sequence[str], league_id: int | None) -> tuple | None:
    version = data_version(session)
    if version is None:
        return None
    messages = tuple((m["role"], normalize(m["content"])) for m in history)
    return messages, league_id, clean_memory(memory), version


def cacheable(reply: AgentReply) -> bool:
    known = {tool.name for tool in TOOLS} - NOT_CACHEABLE_TOOLS
    return (reply.stop_reason == "answer" and not reply.unverified
            and all(call.ok and call.name in known for call in reply.tool_calls))


def get(key: tuple) -> AgentReply | None:
    with _lock:
        hit = _cache.get(key)
        if hit is None:
            return None
        stored_at, reply = hit
        if clock() - stored_at > TTL_SECONDS:
            del _cache[key]
            return None
        _cache.move_to_end(key)
        return reply


def put(key: tuple, reply: AgentReply) -> None:
    """Save a clean answer; one that can't be saved still replaces (drops) the older saved one."""
    if not cacheable(reply):
        with _lock:
            _cache.pop(key, None)
        return
    with _lock:
        _cache[key] = (clock(), reply)
        _cache.move_to_end(key)
        while len(_cache) > MAX_ENTRIES:
            _cache.popitem(last=False)


def clear() -> None:
    with _lock:
        _cache.clear()
