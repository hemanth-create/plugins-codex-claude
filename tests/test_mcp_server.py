"""The MCP server: tool behaviour, and one real round trip over stdio."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import anyio
import pytest

from recall import mcp_server as srv


@pytest.fixture
def workspace(tmp_path, project, monkeypatch):
    """A demo project on disk, an isolated database, and cwd inside the project."""
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "mcp.db"))
    monkeypatch.chdir(project)
    anyio.run(srv.index_project, str(project))
    return project


def test_every_tool_is_registered():
    names = {t.name for t in anyio.run(srv.server.list_tools)}
    assert names == {
        "index_project",
        "list_projects",
        "search_code",
        "trace_calls",
        "get_snippet",
        "impact_of_change",
        "get_architecture",
        "find_dead_code",
        "remember",
        "recall",
        "why",
        "forget",
        "session_context",
    }


def test_every_tool_has_a_description():
    """Descriptions drive when an agent reaches for a tool; a bare name is dead weight."""
    for tool in anyio.run(srv.server.list_tools):
        assert tool.description, f"{tool.name} has no description"
        assert len(tool.description) > 80, f"{tool.name} description is too thin"


def test_index_reports_what_it_did(tmp_path, project, monkeypatch):
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "mcp.db"))
    result = anyio.run(srv.index_project, str(project))
    assert result["files_parsed"] == 2
    assert result["nodes"] > 0
    assert result["errors"] == []


def test_index_rejects_a_non_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "mcp.db"))
    result = anyio.run(srv.index_project, str(tmp_path / "nope"))
    assert "error" in result


def test_search_and_trace(workspace):
    found = srv.search_code("entrypoint")
    assert any(r["name"] == "entrypoint" for r in found)

    traced = srv.trace_calls("pkg.app.entrypoint", direction="callees")
    reached = {n["name"] for level in traced["callees"] for n in level["nodes"]}
    assert "helper" in reached


def test_snippet_and_architecture(workspace):
    assert "def helper" in srv.get_snippet("pkg.app.helper")["source"]

    arch = srv.get_architecture()
    assert arch["totals"]["files"] > 0
    assert any(lang["lang"] == "python" for lang in arch["languages"])


def test_impact_and_dead_code(workspace):
    impact = srv.impact_of_change(["pkg/app.py"])
    assert impact["changed"]

    assert "orphan" in {n["name"] for n in srv.find_dead_code()}


def test_tools_explain_themselves_when_nothing_is_indexed(tmp_path, monkeypatch):
    """An unindexed project should produce a fixable message, not a stack trace."""
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "empty.db"))
    monkeypatch.chdir(tmp_path)

    result = srv.get_architecture()
    assert "error" in result
    assert "index_project" in result["fix"]

    assert "error" in srv.search_code("anything")[0]


def test_remember_and_recall(workspace):
    stored = srv.remember(
        title="Session refresh is deliberately not rotated",
        kind="decision",
        body="Clients cannot retry, so rotation would strand them.",
        anchor_qnames=["pkg.app.Store.load"],
        tags=["auth"],
    )
    assert stored["id"]

    found = srv.recall("rotation")
    assert any("not rotated" in m["title"] for m in found)

    anchored = srv.why("pkg.app.Store.load")
    assert [m["title"] for m in anchored] == ["Session refresh is deliberately not rotated"]


def test_remember_rejects_an_unknown_kind(workspace):
    assert "error" in srv.remember(title="x", kind="vibes")


def test_global_memories_need_no_indexed_project(tmp_path, monkeypatch):
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "global.db"))
    monkeypatch.chdir(tmp_path)

    assert srv.remember(title="Prefer composition", kind="preference", scope="global")["id"]
    assert "error" in srv.remember(title="Local thing", scope="project")


def test_forget_archives(workspace):
    mid = srv.remember(title="Temporary note", kind="todo")["id"]
    assert srv.forget(mid)["status"] == "archived"
    assert not any(m["id"] == mid for m in srv.recall())
    assert "error" in srv.forget(9999)


def test_session_context_carries_preferences_and_project_memory(workspace):
    srv.remember(title="Prefer explicit over implicit", kind="preference", scope="global")
    srv.remember(title="Store.load holds the lock", kind="gotcha", scope="project")

    context = srv.session_context()
    assert context["project"] == "demo"
    assert "python" in context["shape"]
    assert "Prefer explicit over implicit" in {p["title"] for p in context["preferences"]}
    assert "Store.load holds the lock" in {m["title"] for m in context["project_memory"]}


def test_session_context_without_an_indexed_project(tmp_path, monkeypatch):
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "bare.db"))
    monkeypatch.chdir(tmp_path)
    srv.remember(title="Global preference", kind="preference", scope="global")

    context = srv.session_context()
    assert context["project"] is None
    assert "index_project" in context["note"]
    assert [p["title"] for p in context["preferences"]] == ["Global preference"]


def test_cross_project_recall(tmp_path, project, monkeypatch):
    """A lesson stored in one project is findable while working in another."""
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "cross.db"))

    other = tmp_path / "other"
    (other / "pkg").mkdir(parents=True)
    (other / "pkg" / "main.py").write_text("def start():\n    return 1\n")

    monkeypatch.chdir(project)
    anyio.run(srv.index_project, str(project))
    srv.remember(title="Timezone bug in invoice export", kind="gotcha")

    monkeypatch.chdir(other)
    anyio.run(srv.index_project, str(other))

    assert not srv.recall("timezone", scope="current")
    assert any(
        "Timezone" in m["title"] for m in srv.recall("timezone", scope="everywhere")
    )


# --------------------------------------------------------------------------- #
# end to end over the actual protocol
# --------------------------------------------------------------------------- #


def test_stdio_round_trip(tmp_path, project):
    """Launch the server as a subprocess and drive it over stdio like a real client."""
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    env = {**os.environ, "RECALL_DB": str(tmp_path / "wire.db")}
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "recall.mcp_server"],
        env=env,
        cwd=str(project),
    )

    async def exercise() -> tuple[list[str], dict, dict]:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = [t.name for t in (await session.list_tools()).tools]

                indexed = await session.call_tool("index_project", {"path": str(project)})
                traced = await session.call_tool(
                    "trace_calls", {"qname": "pkg.app.helper", "direction": "callers"}
                )
                return tools, _payload(indexed), _payload(traced)

    tools, indexed, traced = anyio.run(exercise)

    assert "session_context" in tools
    assert indexed["files_parsed"] == 2
    callers = {n["name"] for level in traced["callers"] for n in level["nodes"]}
    assert "entrypoint" in callers


def _payload(result) -> dict:
    """Pull the JSON body out of a tool result, whichever way it was returned."""
    if getattr(result, "structuredContent", None):
        content = result.structuredContent
        # Non-object return values are wrapped under a synthetic key.
        return content.get("result", content) if isinstance(content, dict) else content
    return json.loads(result.content[0].text)
