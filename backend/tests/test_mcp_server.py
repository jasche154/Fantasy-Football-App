import asyncio
import json

import pytest
from sqlalchemy.orm import sessionmaker

pytest.importorskip("mcp")

import mcp_server  # noqa: E402  (needs the optional mcp package)
from mcp import Client  # noqa: E402


@pytest.fixture
def server(engine, seeded, monkeypatch):
    monkeypatch.setattr(mcp_server, "SessionLocal", sessionmaker(bind=engine))
    return mcp_server.build_server()


def test_mcp_lists_every_registry_tool(server):
    async def scenario():
        async with Client(server) as client:
            return await client.list_tools()

    tools = asyncio.run(scenario()).tools
    names = {t.name for t in tools}
    assert {"evaluate_trade", "get_buy_low_candidates", "search_players"} <= names
    trade = next(t for t in tools if t.name == "evaluate_trade")
    assert trade.input_schema["required"] == ["give", "get"]


def test_mcp_calls_tools_and_reports_errors(server):
    async def scenario():
        async with Client(server) as client:
            ok = await client.call_tool("search_players", {"query": "buy low"})
            bad = await client.call_tool("get_player_profile", {"player": "Mike Williams"})
            return ok, bad

    ok, bad = asyncio.run(scenario())
    assert not ok.is_error and json.loads(ok.content[0].text)["results"][0]["name"] == "Buy Low Guy"
    assert bad.is_error and "several players" in json.loads(bad.content[0].text)["error"]


def test_run_tool_withholds_snap_data(engine, seeded, monkeypatch):
    monkeypatch.setattr(mcp_server, "SessionLocal", sessionmaker(bind=engine))
    text, is_error = mcp_server.run_tool("get_player_profile", {"player": "Buy Low Guy"})
    assert not is_error and "snap_pct" not in text


def test_run_tool_hides_unexpected_errors(engine, seeded, monkeypatch):
    from tools.registry import Tool, ToolRegistry

    def explode(_session, **_kwargs):
        raise RuntimeError("db password=hunter2")

    monkeypatch.setattr(mcp_server, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(mcp_server, "TOOLS", ToolRegistry([Tool("flaky", "x", {"type": "object", "properties": {}}, explode)]))
    text, is_error = mcp_server.run_tool("flaky", {})
    assert is_error and "hunter2" not in text and "failed unexpectedly" in text


def test_mcp_lists_and_renders_the_workflow_prompts(server):
    async def scenario():
        async with Client(server) as client:
            listed = await client.list_prompts()
            lineup = await client.get_prompt("weekly_lineup_review", {"league": "Family League"})
            trade = await client.get_prompt("evaluate_trade", {"give": "Bijan Robinson", "get": "Puka Nacua, Kyle Pitts"})
            return listed, lineup, trade

    listed, lineup, trade = asyncio.run(scenario())
    assert {p.name for p in listed.prompts} == {"weekly_lineup_review", "waiver_plan", "evaluate_trade"}
    trade_args = next(p for p in listed.prompts if p.name == "evaluate_trade").arguments
    assert [(a.name, a.required) for a in trade_args] == [("give", True), ("get", True), ("league", False)]
    text = lineup.messages[0].content.text
    assert 'league="Family League"' in text and text.index("get_my_team") < text.index("start_sit")
    assert 'give=["Bijan Robinson"], get=["Puka Nacua", "Kyle Pitts"]' in trade.messages[0].content.text


def test_mcp_prompt_errors_are_invalid_params(server):
    from mcp.shared.exceptions import MCPError

    async def scenario(name, arguments):
        async with Client(server) as client:
            try:
                await client.get_prompt(name, arguments)
            except MCPError as exc:     # caught inside the client, before its task group wraps it
                return exc
        return None

    unknown = asyncio.run(scenario("nope", {}))
    missing = asyncio.run(scenario("evaluate_trade", {"give": "Bijan Robinson"}))
    assert unknown is not None and "Unknown prompt" in unknown.message
    assert missing is not None and "'get'" in missing.message
    empty = asyncio.run(scenario("evaluate_trade", {"give": ",", "get": "Bijan Robinson"}))
    assert empty is not None and "'give'" in empty.message


def test_every_tool_a_prompt_names_is_registered():
    from mcp_prompts import PROMPTS
    from tools.definitions import TOOLS

    registered = {t.name for t in TOOLS}
    named = {tool for prompt in PROMPTS.values() for tool, _ in prompt.steps}
    assert named <= registered, named - registered
