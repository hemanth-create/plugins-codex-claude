"""SQLite storage: schema, migrations, connection management.

One database holds every project. Code structure and remembered knowledge live
side by side so a single query can cross from "what calls this" to "why we did
it this way".
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from .config import db_path

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    root            TEXT NOT NULL UNIQUE,
    vcs_head        TEXT,
    last_indexed_at TEXT,
    file_count      INTEGER NOT NULL DEFAULT 0,
    node_count      INTEGER NOT NULL DEFAULT 0,
    edge_count      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS files (
    id         INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    path       TEXT NOT NULL,
    lang       TEXT NOT NULL,
    sha256     TEXT NOT NULL,
    size       INTEGER NOT NULL DEFAULT 0,
    loc        INTEGER NOT NULL DEFAULT 0,
    parsed     INTEGER NOT NULL DEFAULT 0,
    indexed_at TEXT,
    UNIQUE (project_id, path)
);
CREATE INDEX IF NOT EXISTS idx_files_project ON files(project_id);

-- Structural entities. `qname` is the stable identity: a dotted path relative
-- to the project root, e.g. "src.recall.db.connect". Anchors and cross-project
-- lookups key off it, so it must stay stable across re-indexes.
CREATE TABLE IF NOT EXISTS nodes (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    file_id     INTEGER REFERENCES files(id) ON DELETE CASCADE,
    parent_id   INTEGER REFERENCES nodes(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,
    name        TEXT NOT NULL,
    qname       TEXT NOT NULL,
    lang        TEXT,
    signature   TEXT,
    docstring   TEXT,
    start_line  INTEGER NOT NULL DEFAULT 0,
    end_line    INTEGER NOT NULL DEFAULT 0,
    search_text TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_nodes_qname   ON nodes(project_id, qname);
CREATE INDEX IF NOT EXISTS idx_nodes_name    ON nodes(project_id, name);
CREATE INDEX IF NOT EXISTS idx_nodes_file    ON nodes(file_id);
CREATE INDEX IF NOT EXISTS idx_nodes_kind    ON nodes(project_id, kind);
CREATE INDEX IF NOT EXISTS idx_nodes_globname ON nodes(name);

-- Relationships. `dst_id` is NULL when the target could not be resolved inside
-- the project; `dst_hint` then carries the raw callee text so external calls
-- (stdlib, third party) are still visible rather than silently dropped.
CREATE TABLE IF NOT EXISTS edges (
    id         INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    src_id     INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    dst_id     INTEGER REFERENCES nodes(id) ON DELETE CASCADE,
    dst_hint   TEXT,
    kind       TEXT NOT NULL,
    line       INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 1.0
);
CREATE INDEX IF NOT EXISTS idx_edges_src  ON edges(src_id, kind);
CREATE INDEX IF NOT EXISTS idx_edges_dst  ON edges(dst_id, kind);
CREATE INDEX IF NOT EXISTS idx_edges_hint ON edges(project_id, dst_hint);

-- Remembered knowledge. project_id NULL means the memory is global: it applies
-- everywhere and is what makes preferences and cross-project lessons work.
CREATE TABLE IF NOT EXISTS memories (
    id            INTEGER PRIMARY KEY,
    project_id    INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'active',
    supersedes_id INTEGER REFERENCES memories(id) ON DELETE SET NULL,
    pinned        INTEGER NOT NULL DEFAULT 0,
    importance    INTEGER NOT NULL DEFAULT 3,
    source        TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    last_used_at  TEXT,
    use_count     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_mem_project ON memories(project_id, status);
CREATE INDEX IF NOT EXISTS idx_mem_kind    ON memories(kind, status);

CREATE TABLE IF NOT EXISTS memory_tags (
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    tag       TEXT NOT NULL,
    PRIMARY KEY (memory_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_memtags_tag ON memory_tags(tag);

-- Anchors bind a memory to a place in the code. Deliberately keyed by qname and
-- path rather than node id: re-indexing rewrites node ids, and a decision must
-- outlive the row that happened to represent its function last Tuesday.
CREATE TABLE IF NOT EXISTS memory_anchors (
    memory_id  INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    qname      TEXT NOT NULL DEFAULT '',
    path       TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (memory_id, qname, path)
);
CREATE INDEX IF NOT EXISTS idx_anchor_qname ON memory_anchors(project_id, qname);
CREATE INDEX IF NOT EXISTS idx_anchor_path  ON memory_anchors(project_id, path);

CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
    name, qname, search_text, docstring,
    content='nodes', content_rowid='id', tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS nodes_ai AFTER INSERT ON nodes BEGIN
    INSERT INTO nodes_fts(rowid, name, qname, search_text, docstring)
    VALUES (new.id, new.name, new.qname, new.search_text, new.docstring);
END;
CREATE TRIGGER IF NOT EXISTS nodes_ad AFTER DELETE ON nodes BEGIN
    INSERT INTO nodes_fts(nodes_fts, rowid, name, qname, search_text, docstring)
    VALUES ('delete', old.id, old.name, old.qname, old.search_text, old.docstring);
END;
CREATE TRIGGER IF NOT EXISTS nodes_au AFTER UPDATE ON nodes BEGIN
    INSERT INTO nodes_fts(nodes_fts, rowid, name, qname, search_text, docstring)
    VALUES ('delete', old.id, old.name, old.qname, old.search_text, old.docstring);
    INSERT INTO nodes_fts(rowid, name, qname, search_text, docstring)
    VALUES (new.id, new.name, new.qname, new.search_text, new.docstring);
END;

-- Kept in sync by memory.store rather than triggers: the indexed text includes
-- tags, which live in a separate table.
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    title, body, tags, tokenize='unicode61'
);
"""

_SPLIT_RE = re.compile(r"[^0-9A-Za-z]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def split_identifier(text: str) -> str:
    """Expand an identifier into searchable tokens.

    ``parseHTTPResponse`` becomes ``parseHTTPResponse parse HTTP Response`` so
    that a search for "response" finds it. The reference implementation solves
    this with a custom FTS tokenizer written in C; precomputing the tokens gets
    the same result without leaving Python.
    """
    if not text:
        return ""
    tokens: list[str] = []
    for chunk in _SPLIT_RE.split(text):
        if not chunk:
            continue
        tokens.append(chunk)
        parts = _CAMEL_RE.split(chunk)
        if len(parts) > 1:
            tokens.extend(parts)
    seen: dict[str, None] = {}
    for token in tokens:
        seen.setdefault(token, None)
    return " ".join(seen)


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open (creating if needed) the Recall database."""
    target = Path(path) if path is not None else db_path()
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        return
    found = int(row["value"])
    if found > SCHEMA_VERSION:
        raise RuntimeError(
            f"database schema v{found} is newer than this build (v{SCHEMA_VERSION}); "
            "upgrade recall or point RECALL_DB elsewhere"
        )
    # Future versions add their upgrade steps here, keyed off `found`.
