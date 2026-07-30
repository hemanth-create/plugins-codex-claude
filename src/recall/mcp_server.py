"""MCP server exposing the code graph and memory over stdio.

Runs against any MCP client -- Claude Code, Codex, Cursor. Tool descriptions are
deliberately prescriptive about *when* to call each tool rather than only what it
does: an agent that has to guess when a tool applies mostly falls back to reading
files, which is the cost this project exists to avoid.

Each call opens its own SQLite connection. They cost microseconds, WAL handles
concurrent readers, and it sidesteps thread-affinity entirely -- worth more than
the connection reuse it gives up.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Literal

import anyio
from mcp.server import MCPServer

from . import __version__, graph, memory
from .db import connect
from .index import index_project as run_index
from .memory.store import KINDS, Anchor

server = MCPServer(
    name="recall",
    version=__version__,
    instructions=(
        "Persistent code and decision memory. Prefer these tools over reading or "
        "grepping files for structural questions ('what calls this', 'what breaks "
        "if I change X', 'how is this laid out') -- they answer from an index and "
        "cost a fraction of the tokens. Call session_context once at the start of "
        "a task to load standing preferences and prior decisions. When you learn "
        "something worth keeping -- a decision and its reasoning, a rejected "
        "approach, a non-obvious constraint -- store it with remember()."
    ),
)


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def _resolve_project(
    conn: sqlite3.Connection, project: str = ""
) -> sqlite3.Row | None:
    """Find the project by name/root, or the one containing the working directory."""
    if project:
        return conn.execute(
            "SELECT * FROM projects WHERE name = ? OR root = ?", (project, project)
        ).fetchone()

    target = str(Path.cwd().resolve())
    best = None
    for row in conn.execute("SELECT * FROM projects"):
        root = row["root"]
        if target == root or target.startswith(root.rstrip("/") + "/"):
            if best is None or len(root) > len(best["root"]):
                best = row
    return best


def _needs_index(project: str = "") -> dict[str, Any]:
    where = f"project {project!r}" if project else str(Path.cwd())
    return {
        "error": f"no indexed project covers {where}",
        "fix": "call index_project first (it takes well under a second on most repos)",
    }


# --------------------------------------------------------------------------- #
# indexing
# --------------------------------------------------------------------------- #


@server.tool()
async def index_project(
    path: str = ".", name: str = "", force: bool = False
) -> dict[str, Any]:
    """Parse a codebase into the queryable graph. Call this first for any project.

    Re-indexing is incremental -- unchanged files are skipped by content hash, so
    calling it again after edits is cheap and keeps answers current. Run it when
    a project has never been indexed, or after changes you want reflected.

    Args:
        path: Directory to index. Defaults to the working directory.
        name: Project name. Defaults to the directory name.
        force: Re-parse every file, including unchanged ones.
    """
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        return {"error": f"{root} is not a directory"}

    def work() -> dict[str, Any]:
        with _db() as conn:
            stats = run_index(conn, root, name=name or None, force=force)
            return {
                "project": name or root.name,
                "root": str(root),
                "files_parsed": stats.files_parsed,
                "files_unchanged": stats.files_unchanged,
                "files_removed": stats.files_removed,
                "nodes": stats.nodes,
                "edges": stats.edges,
                "edges_resolved": stats.edges_resolved,
                "seconds": round(stats.seconds, 2),
                "errors": stats.errors[:5],
            }

    # Indexing is CPU-bound and can run for seconds on a large repository;
    # keeping it off the event loop leaves the server responsive.
    return await anyio.to_thread.run_sync(work)


@server.tool()
def list_projects() -> list[dict[str, Any]]:
    """List every indexed project with its size and when it was last indexed.

    Use this to see what is already available to query, or to get the exact
    project name to pass to other tools.
    """
    with _db() as conn:
        return [
            {
                "name": r["name"],
                "root": r["root"],
                "files": r["file_count"],
                "nodes": r["node_count"],
                "edges": r["edge_count"],
                "last_indexed_at": r["last_indexed_at"],
            }
            for r in conn.execute("SELECT * FROM projects ORDER BY name")
        ]


# --------------------------------------------------------------------------- #
# code graph
# --------------------------------------------------------------------------- #


@server.tool()
def search_code(
    query: str,
    kind: str = "",
    path_contains: str = "",
    project: str = "",
    all_projects: bool = False,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Find where something is defined, by name or partial name.

    Call this instead of grepping when you want a definition rather than every
    textual mention. Matches split identifiers, so "response" finds
    parseHTTPResponse.

    Args:
        query: Name or fragment to look for.
        kind: Restrict to one of function, method, class, struct, interface, enum, type.
        path_contains: Restrict to files whose path contains this text.
        project: Project name. Defaults to the one containing the working directory.
        all_projects: Search every indexed project instead of just one.
        limit: Maximum results.
    """
    with _db() as conn:
        project_id = None
        if not all_projects:
            row = _resolve_project(conn, project)
            if row is None:
                return [_needs_index(project)]
            project_id = int(row["id"])
        return graph.search_nodes(
            conn,
            query=query,
            project_id=project_id,
            kinds=[kind] if kind else None,
            path_like=path_contains,
            limit=limit,
        )


@server.tool()
def trace_calls(
    qname: str,
    direction: Literal["callers", "callees", "both"] = "both",
    depth: int = 2,
    project: str = "",
) -> dict[str, Any]:
    """Walk the call graph around a function: who calls it, and what it calls.

    This is the tool for "who uses this?", "is this still called?", and "what
    does this actually do downstream?". It sees call sites in files you have not
    opened, which reading files cannot.

    Every edge carries a confidence score: 1.0 for a method matched on the
    caller's own class, 0.9 for a name unique in the project, 0.8 for a dotted
    path matching a qualified name, 0.6 for a same-file disambiguation. Calls
    that leave the project are reported separately as text rather than guessed at.

    Args:
        qname: Qualified name (src.pkg.module.func) or a unique bare name.
        direction: Which way to walk.
        depth: Levels to traverse, 1-5. The graph fans out fast; 2 is usually right.
        project: Project name. Defaults to the one containing the working directory.
    """
    with _db() as conn:
        row = _resolve_project(conn, project)
        if row is None:
            return _needs_index(project)
        return graph.trace(
            conn, int(row["id"]), qname, direction=direction, depth=depth
        )


@server.tool()
def get_snippet(qname: str, context_lines: int = 0, project: str = "") -> dict[str, Any]:
    """Read the source of one symbol without opening the whole file.

    Use after search_code or trace_calls when you need to see the actual
    implementation of a specific function rather than its whole module.

    Args:
        qname: Qualified name or a unique bare name.
        context_lines: Extra lines to include either side.
        project: Project name. Defaults to the one containing the working directory.
    """
    with _db() as conn:
        row = _resolve_project(conn, project)
        if row is None:
            return _needs_index(project)
        return graph.snippet(conn, int(row["id"]), qname, context=context_lines)


@server.tool()
def impact_of_change(
    paths: list[str], depth: int = 2, project: str = ""
) -> dict[str, Any]:
    """What else is affected if these files change.

    Call before editing unfamiliar code, or to scope a review: it returns the
    symbols defined in those files plus everything that calls them, transitively.

    Args:
        paths: Repository-relative file paths.
        depth: How far to walk back through callers, 1-5.
        project: Project name. Defaults to the one containing the working directory.
    """
    with _db() as conn:
        row = _resolve_project(conn, project)
        if row is None:
            return _needs_index(project)
        return graph.impact(conn, int(row["id"]), paths, depth=depth)


@server.tool()
def get_architecture(project: str = "") -> dict[str, Any]:
    """Overview of a codebase: size, languages, most-called symbols, largest files.

    Call this when orienting in an unfamiliar project, before deciding where to
    look. Much cheaper than listing directories and opening files to get the
    same picture.

    Args:
        project: Project name. Defaults to the one containing the working directory.
    """
    with _db() as conn:
        row = _resolve_project(conn, project)
        if row is None:
            return _needs_index(project)
        return graph.architecture(conn, int(row["id"]))


@server.tool()
def find_dead_code(limit: int = 40, project: str = "") -> list[dict[str, Any]]:
    """Functions and methods with no callers anywhere in the project.

    Treat the result as leads, not a delete list: entry points, test helpers,
    framework callbacks, and anything invoked dynamically or from outside the
    project all legitimately appear here.

    Args:
        limit: Maximum results.
        project: Project name. Defaults to the one containing the working directory.
    """
    with _db() as conn:
        row = _resolve_project(conn, project)
        if row is None:
            return [_needs_index(project)]
        return graph.dead_code(conn, int(row["id"]), limit=limit)


# --------------------------------------------------------------------------- #
# memory
# --------------------------------------------------------------------------- #


@server.tool()
def remember(
    title: str,
    kind: Literal["decision", "preference", "convention", "gotcha", "fact", "todo"] = "decision",
    body: str = "",
    tags: list[str] | None = None,
    anchor_qnames: list[str] | None = None,
    anchor_paths: list[str] | None = None,
    scope: Literal["project", "global"] = "project",
    importance: int = 3,
    pinned: bool = False,
) -> dict[str, Any]:
    """Store something worth remembering after this session ends.

    Call this when a decision gets made and the reasoning matters, when an
    approach is tried and rejected, when a non-obvious constraint surfaces, or
    when the user states a standing preference. Prefer storing the *why* -- the
    code already records the what.

    Anchoring is what makes a memory findable later: pass anchor_qnames or
    anchor_paths and the note surfaces whenever that code comes up. Anchors are
    keyed by qualified name, so they survive re-indexing.

    Args:
        title: One line, specific. "Rejected JWT rotation" beats "auth notes".
        kind: decision (a choice and its reasoning), preference (how the user
            likes things done), convention (a project rule), gotcha (a trap worth
            warning about), fact, or todo.
        body: The reasoning. What was tried, what was rejected, and why.
        tags: Lowercase labels for retrieval.
        anchor_qnames: Qualified names this applies to, e.g. src.auth.session.refresh.
        anchor_paths: File paths this applies to.
        scope: "project" ties it to the current codebase; "global" applies it
            everywhere, which is right for preferences and cross-project lessons.
        importance: 1-5, used for ranking.
        pinned: Always surface this in session_context.
    """
    if kind not in KINDS:
        return {"error": f"unknown kind {kind!r}; expected one of {', '.join(KINDS)}"}

    with _db() as conn:
        project_id = None
        if scope == "project":
            row = _resolve_project(conn)
            if row is None:
                return {
                    "error": "no indexed project covers the working directory",
                    "fix": "call index_project first, or pass scope='global'",
                }
            project_id = int(row["id"])

        anchors = [Anchor(qname=q) for q in (anchor_qnames or [])]
        anchors += [Anchor(path=p) for p in (anchor_paths or [])]

        try:
            memory_id = memory.remember(
                conn,
                kind=kind,
                title=title,
                body=body,
                project_id=project_id,
                tags=tags or [],
                anchors=anchors,
                importance=importance,
                pinned=pinned,
                source="mcp",
            )
        except ValueError as exc:
            return {"error": str(exc)}

        return {"id": memory_id, "kind": kind, "scope": scope, "stored": title}


@server.tool()
def recall(
    query: str = "",
    kind: str = "",
    tags: list[str] | None = None,
    scope: Literal["current", "everywhere"] = "current",
    limit: int = 15,
) -> list[dict[str, Any]]:
    """Search stored decisions, preferences, conventions, and gotchas.

    Call this before making a decision that may already have been made, when
    something looks deliberately odd, or when you need the user's standing
    preferences. Free-text search covers titles, bodies, and tags.

    Args:
        query: Free text. Leave empty to list by importance.
        kind: Restrict to decision, preference, convention, gotcha, fact, or todo.
        tags: Restrict to memories carrying all of these tags.
        scope: "current" searches this project plus everything global;
            "everywhere" searches every project you have ever indexed -- use it
            to find how a similar problem was solved elsewhere.
        limit: Maximum results.
    """
    with _db() as conn:
        project_id = None
        if scope == "current":
            row = _resolve_project(conn)
            project_id = int(row["id"]) if row is not None else None
        results = memory.search(
            conn,
            query=query,
            project_id=project_id,
            include_global=True,
            kinds=[kind] if kind else None,
            tags=tags,
            limit=limit,
        )
        return [m.to_dict() for m in results]


@server.tool()
def why(target: str, project: str = "") -> list[dict[str, Any]]:
    """What was recorded about a specific symbol or file.

    Call this before changing code that looks strange, and when a reviewer asks
    why something is the way it is. Matching is prefix-based on qualified names,
    so asking about a class also returns decisions recorded on its methods.

    Args:
        target: A qualified name (src.auth.session.refresh) or a file path.
        project: Project name. Defaults to the one containing the working directory.
    """
    with _db() as conn:
        row = _resolve_project(conn, project)
        if row is None:
            return [_needs_index(project)]
        results = memory.for_code(
            conn, int(row["id"]), qname=target, path=target
        )
        return [m.to_dict() for m in results]


@server.tool()
def forget(memory_id: int, hard: bool = False) -> dict[str, Any]:
    """Archive a memory that is no longer true, or delete it outright.

    Prefer archiving: it keeps the record that the thing was once believed.
    Use supersede-by-storing-a-replacement when a decision is revised rather
    than simply wrong.

    Args:
        memory_id: The id returned by remember() or shown by recall().
        hard: Delete permanently instead of archiving.
    """
    with _db() as conn:
        if memory.forget(conn, memory_id, hard=hard):
            return {"id": memory_id, "status": "deleted" if hard else "archived"}
        return {"error": f"no memory #{memory_id}"}


# --------------------------------------------------------------------------- #
# session priming
# --------------------------------------------------------------------------- #


@server.tool()
def session_context(max_items: int = 12) -> dict[str, Any]:
    """Load standing preferences and this project's prior decisions.

    Call once when starting work in a codebase, before planning. Returns pinned
    global preferences, the highest-value decisions and gotchas recorded for
    this project, and a one-line description of its shape. Deliberately small --
    it is meant to be read every session, not to dump the database.

    Args:
        max_items: Cap on memories returned per category.
    """
    with _db() as conn:
        row = _resolve_project(conn)

        preferences = [
            {"title": m.title, "body": m.body, "kind": m.kind}
            for m in memory.search(
                conn,
                project_id=None,
                include_global=True,
                kinds=["preference", "convention"],
                limit=max_items,
            )
            if m.project_id is None
        ]

        if row is None:
            return {
                "project": None,
                "note": (
                    "no indexed project covers the working directory; "
                    "call index_project to enable code-graph tools"
                ),
                "preferences": preferences,
            }

        project_id = int(row["id"])
        notes = memory.search(
            conn,
            project_id=project_id,
            include_global=False,
            limit=max_items,
        )
        overview = graph.architecture(conn, project_id)
        languages = ", ".join(
            f"{entry['lang']} ({entry['files']})" for entry in overview["languages"][:4]
        )

        return {
            "project": row["name"],
            "root": row["root"],
            "shape": (
                f"{overview['totals']['files']} files, "
                f"{overview['totals']['nodes']} definitions; {languages}"
            ),
            "last_indexed_at": row["last_indexed_at"],
            "preferences": preferences,
            "project_memory": [
                {
                    "id": m.id,
                    "kind": m.kind,
                    "title": m.title,
                    "body": m.body,
                    "anchors": [a.qname or a.path for a in m.anchors],
                }
                for m in notes
            ],
            "hotspots": [h["qname"] for h in overview["hotspots"][:5]],
        }


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
