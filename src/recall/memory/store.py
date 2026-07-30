"""Remembered knowledge: decisions, preferences, conventions, gotchas.

Scope is the important idea here. A memory with ``project_id = None`` is global
and applies everywhere -- that is what makes preferences stick across every
repository and lets a lesson learned in one project surface in another. A
memory with a project id is local to that codebase.

Anchors bind a memory to a place in the code, keyed by qualified name rather
than node id so the link survives re-indexing.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

KINDS = ("decision", "preference", "convention", "gotcha", "fact", "todo")
STATUSES = ("active", "superseded", "archived")


@dataclass
class Anchor:
    """A code location a memory is attached to."""

    qname: str = ""
    path: str = ""

    def is_empty(self) -> bool:
        return not self.qname and not self.path


@dataclass
class Memory:
    id: int
    kind: str
    title: str
    body: str
    project_id: int | None
    project_name: str | None
    status: str
    pinned: bool
    importance: int
    tags: list[str] = field(default_factory=list)
    anchors: list[Anchor] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    use_count: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "body": self.body,
            "scope": self.project_name or "global",
            "status": self.status,
            "pinned": self.pinned,
            "importance": self.importance,
            "tags": self.tags,
            "anchors": [
                {"qname": a.qname, "path": a.path} for a in self.anchors if not a.is_empty()
            ],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fts_text(tags: list[str]) -> str:
    return " ".join(tags)


def _sync_fts(conn: sqlite3.Connection, memory_id: int, title: str, body: str, tags: list[str]) -> None:
    conn.execute("DELETE FROM memories_fts WHERE rowid = ?", (memory_id,))
    conn.execute(
        "INSERT INTO memories_fts(rowid, title, body, tags) VALUES (?,?,?,?)",
        (memory_id, title, body, _fts_text(tags)),
    )


def remember(
    conn: sqlite3.Connection,
    kind: str,
    title: str,
    body: str = "",
    project_id: int | None = None,
    tags: list[str] | None = None,
    anchors: list[Anchor] | None = None,
    importance: int = 3,
    pinned: bool = False,
    source: str = "manual",
    supersedes_id: int | None = None,
) -> int:
    """Store a memory and return its id."""
    if kind not in KINDS:
        raise ValueError(f"unknown memory kind {kind!r}; expected one of {', '.join(KINDS)}")
    if not title.strip():
        raise ValueError("a memory needs a title")

    tags = sorted({t.strip().lower() for t in (tags or []) if t.strip()})
    stamp = _now()

    conn.execute("BEGIN")
    try:
        cursor = conn.execute(
            """INSERT INTO memories(project_id, kind, title, body, importance, pinned,
                                    source, supersedes_id, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                project_id,
                kind,
                title.strip(),
                body.strip(),
                max(1, min(5, importance)),
                1 if pinned else 0,
                source,
                supersedes_id,
                stamp,
                stamp,
            ),
        )
        memory_id = int(cursor.lastrowid)

        if tags:
            conn.executemany(
                "INSERT OR IGNORE INTO memory_tags(memory_id, tag) VALUES (?,?)",
                [(memory_id, tag) for tag in tags],
            )
        for anchor in anchors or []:
            if anchor.is_empty():
                continue
            conn.execute(
                """INSERT OR IGNORE INTO memory_anchors(memory_id, project_id, qname, path)
                   VALUES (?,?,?,?)""",
                (memory_id, project_id, anchor.qname, anchor.path),
            )

        if supersedes_id is not None:
            conn.execute(
                "UPDATE memories SET status = 'superseded', updated_at = ? WHERE id = ?",
                (stamp, supersedes_id),
            )

        _sync_fts(conn, memory_id, title, body, tags)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return memory_id


def _hydrate(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[Memory]:
    if not rows:
        return []
    ids = [int(r["id"]) for r in rows]
    placeholders = ",".join("?" * len(ids))

    tags: dict[int, list[str]] = {}
    for row in conn.execute(
        f"SELECT memory_id, tag FROM memory_tags WHERE memory_id IN ({placeholders})", ids
    ):
        tags.setdefault(int(row["memory_id"]), []).append(row["tag"])

    anchors: dict[int, list[Anchor]] = {}
    for row in conn.execute(
        f"SELECT memory_id, qname, path FROM memory_anchors WHERE memory_id IN ({placeholders})",
        ids,
    ):
        anchors.setdefault(int(row["memory_id"]), []).append(
            Anchor(qname=row["qname"], path=row["path"])
        )

    names = {
        int(r["id"]): r["name"] for r in conn.execute("SELECT id, name FROM projects")
    }

    out = []
    for row in rows:
        mid = int(row["id"])
        pid = row["project_id"]
        out.append(
            Memory(
                id=mid,
                kind=row["kind"],
                title=row["title"],
                body=row["body"],
                project_id=int(pid) if pid is not None else None,
                project_name=names.get(int(pid)) if pid is not None else None,
                status=row["status"],
                pinned=bool(row["pinned"]),
                importance=int(row["importance"]),
                tags=sorted(tags.get(mid, [])),
                anchors=anchors.get(mid, []),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                use_count=int(row["use_count"]),
            )
        )
    return out


_SELECT = """SELECT id, project_id, kind, title, body, status, pinned, importance,
                    created_at, updated_at, use_count
               FROM memories"""


def search(
    conn: sqlite3.Connection,
    query: str = "",
    project_id: int | None = None,
    include_global: bool = True,
    kinds: list[str] | None = None,
    tags: list[str] | None = None,
    limit: int = 20,
    include_archived: bool = False,
) -> list[Memory]:
    """Find memories, ranked by relevance then importance then recency.

    With `project_id` set and `include_global` true (the default) this searches
    the current project *and* everything global -- the cross-project recall path.
    Pass `project_id=None, include_global=False` to search every project at once.
    """
    where: list[str] = []
    params: list = []

    if not include_archived:
        where.append("status = 'active'")

    if project_id is not None:
        if include_global:
            where.append("(project_id = ? OR project_id IS NULL)")
        else:
            where.append("project_id = ?")
        params.append(project_id)

    if kinds:
        where.append(f"kind IN ({','.join('?' * len(kinds))})")
        params.extend(kinds)

    if tags:
        placeholders = ",".join("?" * len(tags))
        where.append(
            f"id IN (SELECT memory_id FROM memory_tags WHERE tag IN ({placeholders}))"
        )
        params.extend(t.lower() for t in tags)

    cleaned = query.strip()
    if cleaned:
        matches = [
            int(r["rowid"])
            for r in conn.execute(
                "SELECT rowid FROM memories_fts WHERE memories_fts MATCH ? ORDER BY rank LIMIT ?",
                (_fts_query(cleaned), limit * 5),
            )
        ]
        if not matches:
            return []
        where.append(f"id IN ({','.join('?' * len(matches))})")
        params.extend(matches)
        order = f"CASE id {' '.join(f'WHEN {m} THEN {i}' for i, m in enumerate(matches))} END"
        order_by = f"pinned DESC, {order}, importance DESC"
    else:
        order_by = "pinned DESC, importance DESC, updated_at DESC"

    sql = _SELECT
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += f" ORDER BY {order_by} LIMIT ?"
    params.append(limit)

    rows = conn.execute(sql, params).fetchall()
    _touch(conn, [int(r["id"]) for r in rows])
    return _hydrate(conn, rows)


def _fts_query(text: str) -> str:
    """Build a forgiving FTS5 query from free text.

    Bare user input can contain FTS operators and blow up; quoting each term and
    OR-ing them keeps recall high and errors at zero.
    """
    terms = [t for t in "".join(c if c.isalnum() else " " for c in text).split() if t]
    if not terms:
        return '""'
    return " OR ".join(f'"{t}"*' for t in terms)


def _touch(conn: sqlite3.Connection, ids: list[int]) -> None:
    if not ids:
        return
    conn.executemany(
        "UPDATE memories SET use_count = use_count + 1, last_used_at = ? WHERE id = ?",
        [(_now(), i) for i in ids],
    )


def for_code(
    conn: sqlite3.Connection,
    project_id: int,
    qname: str = "",
    path: str = "",
    limit: int = 20,
) -> list[Memory]:
    """Memories anchored at a code location.

    Matching is prefix-based on the qualified name, so asking about a class also
    surfaces decisions recorded against its methods.
    """
    clauses = []
    params: list = [project_id]
    if qname:
        clauses.append("(a.qname = ? OR a.qname LIKE ? OR ? LIKE a.qname || '%')")
        params.extend([qname, f"{qname}%", qname])
    if path:
        clauses.append("a.path = ?")
        params.append(path)
    if not clauses:
        return []

    rows = conn.execute(
        f"""SELECT DISTINCT m.id, m.project_id, m.kind, m.title, m.body, m.status, m.pinned,
                   m.importance, m.created_at, m.updated_at, m.use_count
              FROM memories m
              JOIN memory_anchors a ON a.memory_id = m.id
             WHERE a.project_id = ? AND m.status = 'active' AND ({' OR '.join(clauses)})
             ORDER BY m.pinned DESC, m.importance DESC, m.updated_at DESC
             LIMIT ?""",
        [*params, limit],
    ).fetchall()
    return _hydrate(conn, rows)


def get(conn: sqlite3.Connection, memory_id: int) -> Memory | None:
    row = conn.execute(f"{_SELECT} WHERE id = ?", (memory_id,)).fetchone()
    found = _hydrate(conn, [row] if row else [])
    return found[0] if found else None


def update(
    conn: sqlite3.Connection,
    memory_id: int,
    title: str | None = None,
    body: str | None = None,
    importance: int | None = None,
    pinned: bool | None = None,
    status: str | None = None,
) -> bool:
    existing = get(conn, memory_id)
    if existing is None:
        return False

    fields: list[str] = []
    params: list = []
    if title is not None:
        fields.append("title = ?")
        params.append(title.strip())
    if body is not None:
        fields.append("body = ?")
        params.append(body.strip())
    if importance is not None:
        fields.append("importance = ?")
        params.append(max(1, min(5, importance)))
    if pinned is not None:
        fields.append("pinned = ?")
        params.append(1 if pinned else 0)
    if status is not None:
        if status not in STATUSES:
            raise ValueError(f"unknown status {status!r}")
        fields.append("status = ?")
        params.append(status)
    if not fields:
        return True

    fields.append("updated_at = ?")
    params.extend([_now(), memory_id])
    conn.execute(f"UPDATE memories SET {', '.join(fields)} WHERE id = ?", params)

    refreshed = get(conn, memory_id)
    if refreshed is not None:
        _sync_fts(conn, memory_id, refreshed.title, refreshed.body, refreshed.tags)
    return True


def forget(conn: sqlite3.Connection, memory_id: int, hard: bool = False) -> bool:
    """Archive a memory, or delete it outright with `hard`."""
    if hard:
        cursor = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        conn.execute("DELETE FROM memories_fts WHERE rowid = ?", (memory_id,))
        return cursor.rowcount > 0
    return update(conn, memory_id, status="archived")


def add_anchor(
    conn: sqlite3.Connection, memory_id: int, project_id: int, qname: str = "", path: str = ""
) -> bool:
    if not qname and not path:
        return False
    conn.execute(
        "INSERT OR IGNORE INTO memory_anchors(memory_id, project_id, qname, path) VALUES (?,?,?,?)",
        (memory_id, project_id, qname, path),
    )
    return True
