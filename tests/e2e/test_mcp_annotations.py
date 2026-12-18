"""E2E: which tools the server advertises as read-only, and that those tools only read.

Claude Code's plan mode runs an MCP tool without asking only when the tool says
readOnlyHint, whatever the permission allow rules say. A lookup without it asks
for approval on every call; a write with it would run unasked.
"""

from __future__ import annotations

from typing import Any

from tests.e2e.conftest import Arcane, Client
from tests.e2e.test_mcp_discovery import CORE_TOOLS, FULL_ONLY_TOOLS

READ_ONLY = {
    "memory_search",
    "memory_context",
    "memory_details",
    "journey_list",
    "journey_show",
    "artifact_search",
    "artifact_details",
    "insights",
    "trace",
}
# Tools that change stored data. analyze, plugins and the draft tools are in
# neither set: the exact-set check in the test below keeps them unmarked.
WRITES = {
    "memory_save",
    "memory_update",
    "memory_delete",
    "journey_start",
    "journey_update",
    "journey_complete",
    "journey_abandon",
    "journey_delete",
    "link",
    "insights_ack",
    "ingest_git",
    "ingest_gha",
    "ingest_linear",
}
# The server's own usage log, written for every lookup (mcp_server/usage.py).
USAGE_TABLES = {"retrievals", "retrieval_hits"}


def test_only_lookups_are_advertised_read_only(arcane: Arcane) -> None:
    async def scenario(c: Client) -> dict[str, bool | None]:
        tools = (await c.session.list_tools()).tools
        return {t.name: t.annotations.read_only_hint if t.annotations else None for t in tools}

    hints = arcane.run(scenario)
    assert set(hints) == CORE_TOOLS | FULL_ONLY_TOOLS
    assert {name for name, hint in hints.items() if hint is True} == READ_ONLY
    for name in WRITES:
        assert hints[name] is None, f"{name} must not carry a readOnlyHint"

    core = arcane.run(scenario, profile="core")
    assert {name for name, hint in core.items() if hint is True} == READ_ONLY & CORE_TOOLS


def _snapshot(arcane: Arcane) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of every ordinary table except the usage log, sorted so order does not matter."""
    tables = [
        name
        for (name,) in arcane.sql(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "AND sql NOT LIKE 'CREATE VIRTUAL%'"
        )
        if name not in USAGE_TABLES
    ]
    return {name: sorted(arcane.sql(f'SELECT * FROM "{name}"'), key=repr) for name in tables}


def test_read_only_tools_leave_the_store_unchanged(arcane: Arcane) -> None:
    async def seed(c: Client) -> dict[str, str]:
        journey = await c.call("journey_start", title="Pick a store")
        memory = await c.call("memory_save", title="Use SQLite", what="Chose SQLite", journey_id=journey["id"])
        await c.call("ingest_git", max_count=10, journey_id=journey["id"])
        artifacts = await c.call("artifact_search", query="change")
        assert artifacts, "ingest_git stored no commits to look up"
        return {"journey": journey["id"], "memory": memory["id"], "artifact": artifacts[0]["id"]}

    ids = arcane.run(seed)
    before = _snapshot(arcane)

    calls: dict[str, dict[str, Any]] = {
        "memory_search": {"query": "SQLite"},
        "memory_context": {"query": "SQLite"},
        "memory_details": {"memory_id": ids["memory"]},
        "journey_list": {},
        "journey_show": {"journey_id": ids["journey"]},
        "artifact_search": {"query": "change"},
        "artifact_details": {"artifact_id": ids["artifact"]},
        "insights": {},
        "trace": {"entity_type": "journey", "entity_id": ids["journey"]},
    }
    assert set(calls) == READ_ONLY

    async def look(c: Client) -> None:
        for name, arguments in calls.items():
            await c.call(name, **arguments)

    arcane.run(look)
    assert _snapshot(arcane) == before
