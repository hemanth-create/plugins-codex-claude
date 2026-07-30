"""Reading the code graph: search, traversal, impact, architecture.

Every function here returns plain dictionaries. They are consumed by both the
CLI and the MCP server, and the whole point of the project is to hand an agent
compact structured facts instead of file contents.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ..db import split_identifier

CODE_KINDS = ("function", "method", "class", "struct", "interface", "trait", "enum", "type")


def _fts_query(text: str) -> str:
    terms = [t for t in split_identifier(text).split() if t]
    if not terms:
        return '""'
    return " OR ".join(f'"{t}"*' for t in terms)


def _node_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "qname": row["qname"],
        "name": row["name"],
        "kind": row["kind"],
        "lang": row["lang"],
        "path": row["path"],
        "lines": [row["start_line"], row["end_line"]],
        "signature": row["signature"] or "",
    }


_NODE_SELECT = """SELECT n.id, n.qname, n.name, n.kind, n.lang, n.signature,
                         n.start_line, n.end_line, f.path
                    FROM nodes n LEFT JOIN files f ON f.id = n.file_id"""


def search_nodes(
    conn: sqlite3.Connection,
    query: str = "",
    project_id: int | None = None,
    kinds: list[str] | None = None,
    path_like: str = "",
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Find definitions by name, qualified name, or docstring."""
    where: list[str] = []
    params: list[Any] = []

    if project_id is not None:
        where.append("n.project_id = ?")
        params.append(project_id)
    if kinds:
        where.append(f"n.kind IN ({','.join('?' * len(kinds))})")
        params.extend(kinds)
    if path_like:
        where.append("f.path LIKE ?")
        params.append(f"%{path_like}%")

    order = "n.kind, n.qname"
    if query.strip():
        matches = [
            int(r["rowid"])
            for r in conn.execute(
                "SELECT rowid FROM nodes_fts WHERE nodes_fts MATCH ? ORDER BY rank LIMIT ?",
                (_fts_query(query), limit * 8),
            )
        ]
        if not matches:
            return []
        where.append(f"n.id IN ({','.join('?' * len(matches))})")
        params.extend(matches)
        order = f"CASE n.id {' '.join(f'WHEN {m} THEN {i}' for i, m in enumerate(matches))} END"

    sql = _NODE_SELECT
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += f" ORDER BY {order} LIMIT ?"
    params.append(limit)

    return [_node_dict(r) for r in conn.execute(sql, params)]


def find_node(
    conn: sqlite3.Connection, project_id: int, qname: str
) -> sqlite3.Row | None:
    """Resolve a qualified name, falling back to a unique bare-name match."""
    row = conn.execute(
        f"{_NODE_SELECT} WHERE n.project_id = ? AND n.qname = ? LIMIT 1", (project_id, qname)
    ).fetchone()
    if row is not None:
        return row

    rows = conn.execute(
        f"""{_NODE_SELECT} WHERE n.project_id = ? AND (n.name = ? OR n.qname LIKE ?)
             AND n.kind IN ({','.join('?' * len(CODE_KINDS))}) LIMIT 5""",
        (project_id, qname.rsplit(".", 1)[-1], f"%{qname}", *CODE_KINDS),
    ).fetchall()
    return rows[0] if len(rows) == 1 else None


def trace(
    conn: sqlite3.Connection,
    project_id: int,
    qname: str,
    direction: str = "both",
    depth: int = 2,
    limit_per_level: int = 40,
) -> dict[str, Any]:
    """Breadth-first walk of the call graph around a symbol.

    `direction` is "callers", "callees", or "both". Depth is clamped to 5; the
    graph fans out fast and an unbounded walk defeats the token savings.
    """
    start = find_node(conn, project_id, qname)
    if start is None:
        return {"error": f"no symbol matching {qname!r} in this project", "root": qname}

    depth = max(1, min(5, depth))
    result: dict[str, Any] = {"root": _node_dict(start), "depth": depth}

    def walk(forward: bool) -> list[dict[str, Any]]:
        # forward=True follows CALLS out of the node (callees).
        src_col, dst_col = ("src_id", "dst_id") if forward else ("dst_id", "src_id")
        seen = {int(start["id"])}
        frontier = [int(start["id"])]
        levels: list[dict[str, Any]] = []

        for level in range(depth):
            if not frontier:
                break
            placeholders = ",".join("?" * len(frontier))
            rows = conn.execute(
                f"""SELECT n.id, n.qname, n.name, n.kind, n.lang, n.signature,
                           n.start_line, n.end_line, f.path, e.confidence, e.line AS call_line
                      FROM edges e
                      JOIN nodes n ON n.id = e.{dst_col}
                      LEFT JOIN files f ON f.id = n.file_id
                     WHERE e.kind = 'CALLS' AND e.{src_col} IN ({placeholders})
                     LIMIT ?""",
                (*frontier, limit_per_level),
            ).fetchall()

            entries = []
            next_frontier = []
            for row in rows:
                node_id = int(row["id"])
                if node_id in seen:
                    continue
                seen.add(node_id)
                next_frontier.append(node_id)
                entry = _node_dict(row)
                entry["confidence"] = round(float(row["confidence"]), 2)
                entries.append(entry)

            if entries:
                levels.append({"level": level + 1, "nodes": entries})
            frontier = next_frontier
        return levels

    if direction in ("callees", "both"):
        result["callees"] = walk(forward=True)
    if direction in ("callers", "both"):
        result["callers"] = walk(forward=False)

    # Calls we could not resolve inside the project are still worth reporting.
    external = [
        r["dst_hint"]
        for r in conn.execute(
            """SELECT DISTINCT dst_hint FROM edges
                WHERE src_id = ? AND kind = 'CALLS' AND dst_id IS NULL LIMIT 15""",
            (int(start["id"]),),
        )
    ]
    if external:
        result["unresolved_calls"] = external
    return result


def snippet(
    conn: sqlite3.Connection, project_id: int, qname: str, context: int = 0
) -> dict[str, Any]:
    """Return the source text of a symbol."""
    node = find_node(conn, project_id, qname)
    if node is None:
        return {"error": f"no symbol matching {qname!r} in this project"}

    root = conn.execute(
        "SELECT root FROM projects WHERE id = ?", (project_id,)
    ).fetchone()
    if root is None or not node["path"]:
        return {"error": "symbol has no source file on record"}

    target = Path(root["root"]) / node["path"]
    try:
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return {"error": f"cannot read {node['path']}: {exc}"}

    start = max(1, int(node["start_line"]) - context)
    end = min(len(lines), int(node["end_line"]) + context)
    return {
        **_node_dict(node),
        "source": "\n".join(lines[start - 1 : end]),
        "shown_lines": [start, end],
    }


def architecture(conn: sqlite3.Connection, project_id: int, top: int = 15) -> dict[str, Any]:
    """High-level shape of a codebase: size, languages, hotspots, entry points."""
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if project is None:
        return {"error": "unknown project"}

    languages = [
        {"lang": r["lang"], "files": r["files"], "loc": r["loc"] or 0}
        for r in conn.execute(
            """SELECT lang, COUNT(*) files, SUM(loc) loc FROM files
                WHERE project_id = ? GROUP BY lang ORDER BY files DESC""",
            (project_id,),
        )
    ]

    kinds = {
        r["kind"]: r["c"]
        for r in conn.execute(
            "SELECT kind, COUNT(*) c FROM nodes WHERE project_id = ? GROUP BY kind",
            (project_id,),
        )
    }

    hotspots = [
        {"qname": r["qname"], "kind": r["kind"], "path": r["path"], "callers": r["callers"]}
        for r in conn.execute(
            f"""SELECT n.qname, n.kind, f.path, COUNT(e.id) callers
                  FROM nodes n
                  JOIN edges e ON e.dst_id = n.id AND e.kind = 'CALLS'
                  LEFT JOIN files f ON f.id = n.file_id
                 WHERE n.project_id = ?
                 GROUP BY n.id ORDER BY callers DESC LIMIT ?""",
            (project_id, top),
        )
    ]

    largest = [
        {"path": r["path"], "loc": r["loc"], "definitions": r["defs"]}
        for r in conn.execute(
            """SELECT f.path, f.loc, COUNT(n.id) defs
                 FROM files f LEFT JOIN nodes n ON n.file_id = f.id
                WHERE f.project_id = ? AND f.parsed = 1
                GROUP BY f.id ORDER BY f.loc DESC LIMIT ?""",
            (project_id, top),
        )
    ]

    return {
        "project": project["name"],
        "root": project["root"],
        "last_indexed_at": project["last_indexed_at"],
        "vcs_head": project["vcs_head"],
        "totals": {
            "files": project["file_count"],
            "nodes": project["node_count"],
            "edges": project["edge_count"],
        },
        "languages": languages,
        "definition_counts": kinds,
        "hotspots": hotspots,
        "largest_files": largest,
    }


def impact(
    conn: sqlite3.Connection, project_id: int, paths: list[str], depth: int = 2
) -> dict[str, Any]:
    """What else is affected if these files change.

    Collects the symbols defined in the given files, then walks callers outward.
    """
    if not paths:
        return {"changed": [], "affected": []}

    clauses = " OR ".join(["f.path = ?"] * len(paths) + ["f.path LIKE ?"] * len(paths))
    params = [project_id, *paths, *[f"%{p}" for p in paths]]
    changed = conn.execute(
        f"{_NODE_SELECT} WHERE n.project_id = ? AND ({clauses})", params
    ).fetchall()

    if not changed:
        return {"changed": [], "affected": [], "note": "no indexed symbols in those paths"}

    seen = {int(r["id"]) for r in changed}
    frontier = list(seen)
    affected: list[dict[str, Any]] = []

    for _ in range(max(1, min(5, depth))):
        if not frontier:
            break
        placeholders = ",".join("?" * len(frontier))
        rows = conn.execute(
            f"""SELECT n.id, n.qname, n.name, n.kind, n.lang, n.signature,
                       n.start_line, n.end_line, f.path, e.confidence
                  FROM edges e
                  JOIN nodes n ON n.id = e.src_id
                  LEFT JOIN files f ON f.id = n.file_id
                 WHERE e.kind = 'CALLS' AND e.dst_id IN ({placeholders})
                 LIMIT 300""",
            frontier,
        ).fetchall()
        frontier = []
        for row in rows:
            node_id = int(row["id"])
            if node_id in seen:
                continue
            seen.add(node_id)
            frontier.append(node_id)
            entry = _node_dict(row)
            entry["confidence"] = round(float(row["confidence"]), 2)
            affected.append(entry)

    return {
        "changed": [_node_dict(r) for r in changed],
        "affected": affected,
        "risk": "high" if len(affected) > 25 else "medium" if affected else "low",
    }


def dead_code(
    conn: sqlite3.Connection, project_id: int, limit: int = 50
) -> list[dict[str, Any]]:
    """Functions and methods nothing in the project calls.

    Entry points, tests, and anything invoked dynamically or from outside will
    show up here, so this is a lead list rather than a delete list.
    """
    rows = conn.execute(
        f"""{_NODE_SELECT}
             WHERE n.project_id = ?
               AND n.kind IN ('function','method')
               AND NOT EXISTS (SELECT 1 FROM edges e WHERE e.dst_id = n.id AND e.kind='CALLS')
               AND NOT EXISTS (SELECT 1 FROM edges e2 WHERE e2.project_id = n.project_id
                                 AND e2.dst_hint = n.name)
             ORDER BY f.path, n.start_line LIMIT ?""",
        (project_id, limit),
    )
    return [_node_dict(r) for r in rows]
