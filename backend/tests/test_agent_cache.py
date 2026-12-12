"""Ask AI answer cache: same conversation on unchanged data -> no second LLM call."""
from database.models import DataLoad
from services import agent_cache
from services.agent import AgentReply, ToolCallTrace
from tests.agent_fakes import ScriptedLLM, call

QUESTION = {"messages": [{"role": "user", "content": "Buy lows?"}]}
TOOL_ANSWER = ({"content": None, "tool_calls": [
    {"id": "1", "name": "get_buy_low_candidates", "arguments": "{\"limit\": 1}"}]},
    {"content": "Buy Low Guy.", "tool_calls": []})


def use_llm(monkeypatch, *steps) -> list[ScriptedLLM]:
    """Each request builds a new client from the remaining steps; returns the clients built."""
    remaining, built = list(steps), []

    def build(_settings):
        llm = ScriptedLLM([])
        llm.steps = remaining                # shared, so each request takes the next steps
        built.append(llm)
        return llm
    monkeypatch.setattr("api.agent_routes.build_llm_client", build)
    return built


def reply(**overrides) -> AgentReply:
    return AgentReply(**{"reply": "ok", "tool_calls": (), **overrides})


def test_same_question_is_answered_from_the_cache(client, monkeypatch):
    built = use_llm(monkeypatch, *TOOL_ANSWER)
    first = client.post("/api/agent/chat", json=QUESTION).json()
    # Case, spacing and punctuation don't make a new question.
    second = client.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "  buy LOWS  "}]}).json()
    assert first["cached"] is False and second["cached"] is True
    assert second["reply"] == first["reply"] == "Buy Low Guy." and second["answered_by"] == "ai"
    assert second["tool_calls"] == first["tool_calls"]
    assert len(built) == 1                   # the second request built no LLM client at all


def test_fresh_skips_the_cache_and_replaces_the_entry(client, monkeypatch):
    use_llm(monkeypatch, *TOOL_ANSWER, {"content": "Nobody this week.", "tool_calls": []})
    client.post("/api/agent/chat", json=QUESTION)
    fresh = client.post("/api/agent/chat", json={**QUESTION, "fresh": True}).json()
    assert fresh["cached"] is False and fresh["reply"] == "Nobody this week."
    again = client.post("/api/agent/chat", json=QUESTION).json()
    assert again["cached"] is True and again["reply"] == "Nobody this week."


def test_new_data_misses_the_cache(client, engine, monkeypatch):
    from sqlalchemy.orm import Session

    use_llm(monkeypatch, *TOOL_ANSWER, *TOOL_ANSWER)
    client.post("/api/agent/chat", json=QUESTION)
    with Session(engine) as session:
        session.add(DataLoad(seasons="2026"))
        session.commit()
    assert client.post("/api/agent/chat", json=QUESTION).json()["cached"] is False


def test_an_answer_that_remembered_a_fact_is_not_stored(client, monkeypatch):
    message = {"messages": [{"role": "user", "content": "I'm 5-3"}]}
    use_llm(monkeypatch, call("remember", {"fact": "I'm 5-3"}), {"content": "Noted.", "tool_calls": []},
            call("remember", {"fact": "I'm 5-3"}), {"content": "Noted.", "tool_calls": []})
    assert client.post("/api/agent/chat", json=message).json()["cached"] is False
    assert client.post("/api/agent/chat", json=message).json()["cached"] is False


def test_an_answer_that_cannot_be_saved_drops_the_older_saved_one():
    agent_cache.put(("k",), reply())
    assert agent_cache.get(("k",)) is not None
    agent_cache.put(("k",), reply(unverified=("99.9",)))          # e.g. "Ask again" came back unverified
    assert agent_cache.get(("k",)) is None


def test_only_clean_answers_are_cacheable():
    read = ToolCallTrace(name="get_my_team", arguments={}, ok=True)
    assert agent_cache.cacheable(reply(tool_calls=(read,)))
    assert not agent_cache.cacheable(reply(unverified=("99.9",)))
    assert not agent_cache.cacheable(reply(stop_reason="out_of_rounds"))
    assert not agent_cache.cacheable(reply(tool_calls=(ToolCallTrace(name="remember", arguments={}, ok=True),)))
    assert not agent_cache.cacheable(reply(tool_calls=(ToolCallTrace(name="set_lineup", arguments={}, ok=True),)))
    failed = ToolCallTrace(name="get_my_team", arguments={}, ok=False)       # "couldn't reach Yahoo" must not stick
    assert not agent_cache.cacheable(reply(tool_calls=(read, failed)))


def test_key_covers_league_and_memory(session):
    history = [{"role": "user", "content": "Who should I start?"}]
    base = agent_cache.cache_key(session, history, [], None)
    assert base == agent_cache.cache_key(session, [{"role": "user", "content": "who should i start"}], [], None)
    assert base != agent_cache.cache_key(session, history, [], 1)
    assert base != agent_cache.cache_key(session, history, ["I'm 5-3"], None)
    assert agent_cache.cache_key(session, history, [" I'm 5-3 "], None) == \
        agent_cache.cache_key(session, history, ["I'm 5-3"], None)       # memory is cleaned first


def test_entries_expire(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(agent_cache, "clock", lambda: now[0])
    agent_cache.put(("k",), reply())
    now[0] += agent_cache.TTL_SECONDS - 1
    assert agent_cache.get(("k",)) == reply()
    now[0] += 2
    assert agent_cache.get(("k",)) is None


def test_cache_is_bounded_and_keeps_recently_used():
    for i in range(agent_cache.MAX_ENTRIES):
        agent_cache.put((i,), reply())
    agent_cache.get((0,))                    # used: no longer the oldest
    agent_cache.put(("new",), reply())
    assert agent_cache.get((0,)) is not None and agent_cache.get((1,)) is None
    assert len(agent_cache._cache) == agent_cache.MAX_ENTRIES


def test_a_failed_stamp_query_leaves_the_session_usable(session, monkeypatch):
    from sqlalchemy import select
    from sqlalchemy.exc import OperationalError

    from database.models import League

    real, calls = session.execute, []

    def execute(statement, *args, **kwargs):
        if not calls:
            calls.append(1)
            real(select(League.id))                         # a transaction is open when the stamp query fails
            raise OperationalError("select", {}, Exception("locked"))
        return real(statement, *args, **kwargs)
    monkeypatch.setattr(session, "execute", execute)
    rolled_back = []
    monkeypatch.setattr(session, "rollback", lambda: rolled_back.append(1))
    assert agent_cache.data_version(session) is None and rolled_back == [1]
    assert session.scalars(select(League.id)).all() == []    # later queries in the request still run


def test_stamp_moves_on_source_refreshes_and_status_updates(session):
    from datetime import datetime

    from sqlalchemy import select

    from database.models import Player, PlayerStatus, WeeklySourceProjection

    first = agent_cache.data_version(session)
    session.add(WeeklySourceProjection(season=2026, week=9, source="espn", player_name="Buy Low Guy"))
    session.commit()
    second = agent_cache.data_version(session)
    assert second != first
    player_id = session.scalar(select(Player.id).limit(1))
    session.merge(PlayerStatus(player_id=player_id, injury_status="Out", fetched_at=datetime(2030, 1, 1)))
    session.commit()
    assert agent_cache.data_version(session) != second
