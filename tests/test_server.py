"""Tool tests through a real MCP client, connected in memory. The queries are faked."""

import subprocess
import sys

import pytest
from mcp import Client

from nfl_mcp import queries
from nfl_mcp.server import mcp

OVERVIEW = {
    "league": "Test League",
    "season": 2026,
    "week": 3,
    "status": "in_season",
    "playoffs_start_week": 15,
    "starting_slots": ["QB"],
    "scoring": {"rec": 1.0},
    "standings": [],
    "data": {"source": "database", "updated_at": None},
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_every_tool_is_described_and_read_only():
    async with Client(mcp) as client:
        for tool in (await client.list_tools()).tools:
            assert tool.description, tool.name
            assert tool.annotations and tool.annotations.read_only_hint, tool.name


@pytest.mark.anyio
async def test_league_overview(monkeypatch):
    monkeypatch.setattr(queries, "league_overview", lambda season: {**OVERVIEW, "season": season})
    async with Client(mcp) as client:
        result = await client.call_tool("get_league_overview", {"season": 2025})
    assert not result.is_error
    assert result.structured_content["season"] == 2025


@pytest.mark.anyio
async def test_lookup_problems_reach_claude(monkeypatch):
    def fail(season):
        raise queries.LookupFailed("Seasons available: 2026.")

    monkeypatch.setattr(queries, "league_overview", fail)
    async with Client(mcp) as client:
        result = await client.call_tool("get_league_overview", {"season": 1999})
    assert result.is_error
    assert "Seasons available: 2026." in result.content[0].text


def test_server_does_not_load_polars():
    code = "import sys, nfl_mcp.cli, nfl_mcp.server; sys.exit('polars' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


@pytest.mark.anyio
async def test_roster_defaults_to_the_users_team(monkeypatch):
    monkeypatch.setattr(queries, "roster", lambda team, season: {"asked": [team, season]})
    async with Client(mcp) as client:
        mine = await client.call_tool("get_roster", {})
        other = await client.call_tool("get_roster", {"team": "rival", "season": 2025})
    assert mine.structured_content == {"asked": [None, None]}
    assert other.structured_content == {"asked": ["rival", 2025]}


@pytest.mark.anyio
async def test_tools_offered():
    async with Client(mcp) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names == {
        "get_league_overview", "get_roster", "get_player_stats", "get_matchup",
        "find_free_agents", "compare_players", "grade_draft", "run_sql",
    }  # fmt: skip


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_matchup", {"week": 19}),
        ("get_player_stats", {"player": "Quinn Example", "season": 2001}),
        ("find_free_agents", {"position": "DEF"}),
        ("find_free_agents", {"limit": 500}),
        ("compare_players", {"players": ["Quinn Example"]}),
    ],
)
async def test_bad_inputs_are_stopped_before_any_query(monkeypatch, tool, arguments):
    def connect():
        raise AssertionError("reached the database")

    monkeypatch.setattr(queries, "connect", connect)
    async with Client(mcp) as client:
        result = await client.call_tool(tool, arguments)
    assert result.is_error
    assert "validation error" in result.content[0].text
