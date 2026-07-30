"""Graph queries: search, trace, snippet, impact, architecture."""

from __future__ import annotations

from recall import graph
from recall.index import ensure_project


def _pid(conn, project):
    return ensure_project(conn, project)


def test_search_finds_by_partial_name(indexed):
    conn, project, _ = indexed
    results = graph.search_nodes(conn, "entrypoint", project_id=_pid(conn, project))
    assert any(r["name"] == "entrypoint" for r in results)


def test_search_filters_by_kind(indexed):
    conn, project, _ = indexed
    results = graph.search_nodes(
        conn, "store", project_id=_pid(conn, project), kinds=["class"]
    )
    assert results
    assert all(r["kind"] == "class" for r in results)


def test_search_across_all_projects(indexed):
    conn, _, _ = indexed
    assert graph.search_nodes(conn, "helper", project_id=None)


def test_trace_finds_callees(indexed):
    conn, project, _ = indexed
    result = graph.trace(conn, _pid(conn, project), "pkg.app.entrypoint", direction="callees")
    reached = {n["name"] for level in result["callees"] for n in level["nodes"]}
    assert "helper" in reached


def test_trace_finds_callers(indexed):
    conn, project, _ = indexed
    result = graph.trace(conn, _pid(conn, project), "pkg.app.helper", direction="callers")
    reached = {n["name"] for level in result["callers"] for n in level["nodes"]}
    assert "entrypoint" in reached


def test_trace_accepts_a_bare_name(indexed):
    conn, project, _ = indexed
    result = graph.trace(conn, _pid(conn, project), "helper")
    assert "error" not in result


def test_trace_reports_missing_symbol(indexed):
    conn, project, _ = indexed
    result = graph.trace(conn, _pid(conn, project), "nope.not.here")
    assert "error" in result


def test_trace_reports_calls_leaving_the_project(indexed):
    conn, project, _ = indexed
    result = graph.trace(conn, _pid(conn, project), "pkg.app.orphan")
    assert result.get("unresolved_calls")


def test_snippet_returns_real_source(indexed):
    conn, project, _ = indexed
    result = graph.snippet(conn, _pid(conn, project), "pkg.app.helper")
    assert "def helper" in result["source"]
    assert "value * 2" in result["source"]


def test_snippet_reports_missing_symbol(indexed):
    conn, project, _ = indexed
    assert "error" in graph.snippet(conn, _pid(conn, project), "does.not.exist")


def test_architecture_summarises_the_codebase(indexed):
    conn, project, _ = indexed
    result = graph.architecture(conn, _pid(conn, project))
    assert result["totals"]["files"] > 0
    langs = {entry["lang"] for entry in result["languages"]}
    assert "python" in langs
    assert result["definition_counts"].get("function")


def test_impact_walks_back_to_callers(indexed):
    conn, project, _ = indexed
    result = graph.impact(conn, _pid(conn, project), ["pkg/app.py"])
    assert result["changed"]
    assert result["risk"] in {"low", "medium", "high"}


def test_impact_handles_unknown_paths(indexed):
    conn, project, _ = indexed
    result = graph.impact(conn, _pid(conn, project), ["nowhere/missing.py"])
    assert result["changed"] == []


def test_dead_code_finds_the_orphan(indexed):
    conn, project, _ = indexed
    names = {n["name"] for n in graph.dead_code(conn, _pid(conn, project))}
    assert "orphan" in names
    assert "helper" not in names  # entrypoint calls it
