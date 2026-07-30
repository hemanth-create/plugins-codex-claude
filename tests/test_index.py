"""Indexing, parsing, and call resolution."""

from __future__ import annotations

from recall.db import split_identifier
from recall.index import index_project


def _qnames(conn, kind=None):
    sql = "SELECT qname FROM nodes"
    params = ()
    if kind:
        sql += " WHERE kind = ?"
        params = (kind,)
    return {r["qname"] for r in conn.execute(sql, params)}


def test_split_identifier_expands_camel_and_snake():
    tokens = split_identifier("parseHTTPResponse").split()
    assert "parseHTTPResponse" in tokens
    assert "parse" in tokens
    assert "Response" in tokens

    snake = split_identifier("read_file_bytes").split()
    assert {"read", "file", "bytes"} <= set(snake)


def test_indexes_definitions_across_languages(indexed):
    conn, _, stats = indexed
    assert stats.files_parsed == 2  # app.py + widget.ts; README is data-only

    names = {r["name"] for r in conn.execute("SELECT name FROM nodes")}
    assert {"Store", "helper", "entrypoint", "orphan"} <= names
    assert {"Widget", "format"} <= names


def test_methods_are_distinguished_from_functions(indexed):
    conn, _, _ = indexed
    kinds = {
        r["name"]: r["kind"] for r in conn.execute("SELECT name, kind FROM nodes")
    }
    assert kinds["helper"] == "function"
    assert kinds["open"] == "method"
    assert kinds["Store"] == "class"


def test_gitignored_files_are_skipped(indexed):
    conn, _, _ = indexed
    assert not any("never_indexed" in q for q in _qnames(conn))


def test_resolves_internal_calls(indexed):
    conn, _, _ = indexed
    edges = {
        (r["src"], r["dst"])
        for r in conn.execute(
            """SELECT s.name src, d.name dst FROM edges e
                 JOIN nodes s ON s.id = e.src_id
                 JOIN nodes d ON d.id = e.dst_id
                WHERE e.kind = 'CALLS'"""
        )
    }
    assert ("entrypoint", "helper") in edges
    assert ("load", "open") in edges  # self.open(...) inside the class


def test_external_calls_are_not_bound_to_project_symbols(indexed):
    """os.environ.get must not resolve to a project function named `get`.

    Name-only matching makes this mistake and reports it confidently, which is
    the failure mode this resolver is built to avoid.
    """
    conn, _, _ = indexed
    resolved_hints = {
        r["dst_hint"]
        for r in conn.execute(
            "SELECT dst_hint FROM edges WHERE dst_id IS NOT NULL AND kind = 'CALLS'"
        )
    }
    assert not any(h and h.startswith("os.") for h in resolved_hints)
    assert not any(h and h.startswith("sqlite3.") for h in resolved_hints)


def test_chained_call_does_not_create_a_phantom_edge(indexed):
    """`self.open("db").execute(k)` is one call to `open`, not two."""
    conn, _, _ = indexed
    count = conn.execute(
        """SELECT COUNT(*) c FROM edges e
             JOIN nodes s ON s.id = e.src_id
             JOIN nodes d ON d.id = e.dst_id
            WHERE e.kind = 'CALLS' AND s.name = 'load' AND d.name = 'open'"""
    ).fetchone()["c"]
    assert count == 1


def test_dynamic_receivers_stay_unresolved(indexed):
    conn, _, _ = indexed
    dynamic = [
        r["dst_hint"]
        for r in conn.execute("SELECT dst_hint, dst_id FROM edges WHERE dst_hint LIKE '?.%'")
    ]
    assert dynamic, "expected at least one dynamically-received call"
    bound = conn.execute(
        "SELECT COUNT(*) c FROM edges WHERE dst_hint LIKE '?.%' AND dst_id IS NOT NULL"
    ).fetchone()["c"]
    assert bound == 0


def test_every_resolved_edge_carries_confidence(indexed):
    conn, _, _ = indexed
    bad = conn.execute(
        "SELECT COUNT(*) c FROM edges WHERE dst_id IS NOT NULL AND confidence <= 0"
    ).fetchone()["c"]
    assert bad == 0


def test_reindex_is_incremental(indexed):
    conn, project, first = indexed
    second = index_project(conn, project)
    assert second.files_parsed == 0
    assert second.files_unchanged == first.files_seen
    assert second.nodes == 0


def test_edited_file_is_reparsed(indexed):
    conn, project, _ = indexed
    target = project / "pkg" / "app.py"
    target.write_text(target.read_text() + "\n\ndef added_later():\n    return helper(1)\n")

    stats = index_project(conn, project)
    assert stats.files_parsed == 1
    assert any("added_later" in q for q in _qnames(conn))


def test_deleted_file_is_pruned(indexed):
    conn, project, _ = indexed
    (project / "pkg" / "widget.ts").unlink()

    stats = index_project(conn, project)
    assert stats.files_removed == 1
    assert not any("Widget" in q for q in _qnames(conn))
