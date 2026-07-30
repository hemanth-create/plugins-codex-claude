"""Indexing pipeline: discover -> parse -> store -> resolve.

Resolution is deliberately heuristic. The reference implementation embeds a
type-inference layer to resolve calls exactly; here every edge carries a
confidence score instead, so callers can tell a certain edge from a guess rather
than being handed guesses dressed as facts.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ..db import split_identifier
from .discover import DiscoveredFile, discover, git_head
from .languages import DATA_LANGUAGES
from .parse import parse_file

#: Prefixes meaning "a member of the enclosing class".
_SELF_PREFIXES = ("self.", "this.", "cls.", "Self::", "self::")


@dataclass
class IndexStats:
    project_id: int = 0
    files_seen: int = 0
    files_parsed: int = 0
    files_unchanged: int = 0
    files_removed: int = 0
    nodes: int = 0
    edges: int = 0
    edges_resolved: int = 0
    errors: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def summary(self) -> str:
        return (
            f"{self.files_parsed} parsed / {self.files_unchanged} unchanged, "
            f"{self.nodes} nodes, {self.edges} edges "
            f"({self.edges_resolved} resolved) in {self.seconds:.2f}s"
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ensure_project(conn: sqlite3.Connection, root: Path, name: str | None = None) -> int:
    """Return the project id for `root`, creating the row if needed."""
    resolved = str(root.resolve())
    row = conn.execute("SELECT id FROM projects WHERE root = ?", (resolved,)).fetchone()
    if row is not None:
        return int(row["id"])
    cursor = conn.execute(
        "INSERT INTO projects(name, root) VALUES (?, ?)",
        (name or root.resolve().name, resolved),
    )
    return int(cursor.lastrowid)


def _store_file(
    conn: sqlite3.Connection,
    project_id: int,
    found: DiscoveredFile,
    parsed: bool,
    loc: int,
) -> int:
    conn.execute(
        "DELETE FROM files WHERE project_id = ? AND path = ?", (project_id, found.path)
    )
    cursor = conn.execute(
        """INSERT INTO files(project_id, path, lang, sha256, size, loc, parsed, indexed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            project_id,
            found.path,
            found.lang,
            found.sha256,
            found.size,
            loc,
            1 if parsed else 0,
            _now(),
        ),
    )
    return int(cursor.lastrowid)


def index_project(
    conn: sqlite3.Connection,
    root: Path,
    name: str | None = None,
    force: bool = False,
) -> IndexStats:
    """Index (or re-index) a project into the graph.

    Files whose content hash is unchanged are left alone unless `force` is set,
    which makes re-indexing a large repository cheap after the first pass.
    """
    started = time.perf_counter()
    root = root.resolve()
    stats = IndexStats()
    project_id = ensure_project(conn, root, name)
    stats.project_id = project_id

    found = discover(root)
    stats.files_seen = len(found)
    by_path = {f.path: f for f in found}

    known = {
        row["path"]: (row["id"], row["sha256"])
        for row in conn.execute(
            "SELECT id, path, sha256 FROM files WHERE project_id = ?", (project_id,)
        )
    }

    conn.execute("BEGIN")
    try:
        # Drop files that disappeared; cascades clear their nodes and edges.
        for path, (file_id, _) in known.items():
            if path not in by_path:
                conn.execute("DELETE FROM files WHERE id = ?", (file_id,))
                stats.files_removed += 1

        for item in found:
            previous = known.get(item.path)
            if previous is not None and previous[1] == item.sha256 and not force:
                stats.files_unchanged += 1
                continue

            if item.lang in DATA_LANGUAGES or not item.parsable:
                _store_file(conn, project_id, item, parsed=False, loc=0)
                continue

            try:
                source = item.abs_path.read_bytes()
            except OSError as exc:
                stats.errors.append(f"{item.path}: {exc}")
                continue

            result = parse_file(source, item.path, item.lang)
            if result.error:
                stats.errors.append(f"{item.path}: {result.error}")
                _store_file(conn, project_id, item, parsed=False, loc=0)
                continue

            loc = source.count(b"\n") + 1
            file_id = _store_file(conn, project_id, item, parsed=True, loc=loc)
            stats.files_parsed += 1

            ids: list[int] = []
            for raw in result.nodes:
                parent_id = ids[raw.parent] if raw.parent >= 0 else None
                cursor = conn.execute(
                    """INSERT INTO nodes(project_id, file_id, parent_id, kind, name, qname,
                                         lang, signature, docstring, start_line, end_line,
                                         search_text)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        project_id,
                        file_id,
                        parent_id,
                        raw.kind,
                        raw.name,
                        raw.qname,
                        item.lang,
                        raw.signature,
                        raw.docstring,
                        raw.start_line,
                        raw.end_line,
                        split_identifier(f"{raw.name} {raw.qname}"),
                    ),
                )
                ids.append(int(cursor.lastrowid))

            stats.nodes += len(ids)

            edge_rows = [
                (project_id, ids[e.src], e.kind, e.target, e.line)
                for e in result.edges
                if 0 <= e.src < len(ids)
            ]
            if edge_rows:
                conn.executemany(
                    """INSERT INTO edges(project_id, src_id, kind, dst_hint, line, confidence)
                       VALUES (?,?,?,?,?,0.0)""",
                    edge_rows,
                )
                stats.edges += len(edge_rows)

        stats.edges_resolved = resolve_edges(conn, project_id)

        conn.execute(
            """UPDATE projects
                  SET last_indexed_at = ?, vcs_head = ?,
                      file_count = (SELECT COUNT(*) FROM files WHERE project_id = ?),
                      node_count = (SELECT COUNT(*) FROM nodes WHERE project_id = ?),
                      edge_count = (SELECT COUNT(*) FROM edges WHERE project_id = ?)
                WHERE id = ?""",
            (_now(), git_head(root), project_id, project_id, project_id, project_id),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    stats.seconds = time.perf_counter() - started
    return stats


def _segments(target: str) -> list[str]:
    """Split a call target as written into its dotted path segments.

    ``os.environ.get(x)`` -> ``["os", "environ", "get"]``. Grammar-specific
    separators are normalised so Rust's ``::`` and PHP's ``\\`` behave the same.
    """
    cleaned = target.split("(", 1)[0].strip()
    for separator in ("::", "->", "\\"):
        cleaned = cleaned.replace(separator, ".")
    # "?" is the parser's marker for a receiver it could not name statically.
    # It must survive stripping: dropping it would collapse "?.render" to the
    # bare name "render" and let it bind to any method with that name.
    parts = [p.strip("!&* \t") for p in cleaned.split(".")]
    return [p for p in parts if p]


def resolve_edges(conn: sqlite3.Connection, project_id: int) -> int:
    """Point unresolved edges at project nodes where we can identify the target.

    Tiers, most trustworthy first:
      1.0  `self.foo` matched to a method on the caller's own class
      0.9  a bare `foo()` whose name is unique in the project
      0.8  a dotted `a.b.foo()` whose path matches the tail of a qualified name
      0.6  several candidates for a bare name, one in the caller's file
    Anything less certain stays unresolved, keeping `dst_hint` for display.

    The dotted case must match a *suffix* rather than just the last segment.
    Reducing `os.environ.get` to `get` and binding it to a project function of
    that name manufactures edges that look confident and are simply wrong; most
    dotted calls in any codebase go to libraries, not inward.
    """
    by_name: dict[str, list[sqlite3.Row]] = {}
    by_suffix: dict[str, list[sqlite3.Row]] = {}
    for row in conn.execute(
        """SELECT id, name, qname, file_id, parent_id, kind
             FROM nodes
            WHERE project_id = ? AND kind IN ('function','method','class','struct','interface','type','trait','enum')""",
        (project_id,),
    ):
        by_name.setdefault(row["name"], []).append(row)
        parts = _segments(row["qname"])
        for size in (2, 3):
            if len(parts) >= size:
                by_suffix.setdefault(".".join(parts[-size:]), []).append(row)

    # Ancestor class for every node, used to resolve `self.` calls.
    parents = {
        int(r["id"]): (r["parent_id"], r["kind"])
        for r in conn.execute(
            "SELECT id, parent_id, kind FROM nodes WHERE project_id = ?", (project_id,)
        )
    }

    def enclosing_class(node_id: int) -> int | None:
        seen = 0
        current: int | None = node_id
        while current is not None and seen < 12:
            parent_id, _ = parents.get(current, (None, ""))
            if parent_id is None:
                return None
            _, parent_kind = parents.get(int(parent_id), (None, ""))
            if parent_kind in {"class", "struct", "trait", "impl", "interface"}:
                return int(parent_id)
            current = int(parent_id)
            seen += 1
        return None

    updates: list[tuple[int, float, int]] = []
    unresolved = conn.execute(
        """SELECT e.id, e.src_id, e.dst_hint, n.file_id
             FROM edges e JOIN nodes n ON n.id = e.src_id
            WHERE e.project_id = ? AND e.dst_id IS NULL AND e.kind IN ('CALLS','INHERITS')""",
        (project_id,),
    ).fetchall()

    for edge in unresolved:
        hint = edge["dst_hint"] or ""
        parts = _segments(hint)
        if not parts:
            continue
        name = parts[-1]

        # `self.foo` / `this.foo`: look for the method on the caller's own class.
        if hint.startswith(_SELF_PREFIXES):
            owner = enclosing_class(int(edge["src_id"]))
            if owner is not None:
                match = next(
                    (c for c in by_name.get(name, []) if c["parent_id"] == owner), None
                )
                if match is not None:
                    updates.append((int(match["id"]), 1.0, int(edge["id"])))
                    continue

        # Dotted call: require the written path to match the tail of a qualified
        # name, longest first. Unmatched means it left the project.
        if len(parts) > 1:
            for size in (3, 2):
                if len(parts) < size:
                    continue
                candidates = by_suffix.get(".".join(parts[-size:]))
                if candidates and len(candidates) == 1:
                    updates.append((int(candidates[0]["id"]), 0.8, int(edge["id"])))
                    break
            continue

        # Bare call: the name alone has to identify it.
        candidates = by_name.get(name)
        if not candidates:
            continue
        if len(candidates) == 1:
            updates.append((int(candidates[0]["id"]), 0.9, int(edge["id"])))
            continue
        same_file = [c for c in candidates if c["file_id"] == edge["file_id"]]
        if len(same_file) == 1:
            updates.append((int(same_file[0]["id"]), 0.6, int(edge["id"])))

    if updates:
        conn.executemany(
            "UPDATE edges SET dst_id = ?, confidence = ? WHERE id = ?", updates
        )
    return len(updates)
