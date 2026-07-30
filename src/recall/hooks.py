"""Claude Code hook handlers.

Hooks are what turn this from a database you have to remember to query into
something that just shows up. `session-start` injects standing preferences and
this project's recorded decisions before the first prompt; `refresh` keeps the
graph current after edits.

Every handler is written to fail quietly. A hook that errors or hangs degrades
the session it was meant to help, so anything unexpected exits 0 with no output
and the session proceeds as if the plugin were not installed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

MAX_PREFERENCES = 8
MAX_PROJECT_NOTES = 10
MAX_BODY_CHARS = 220


def _read_event() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _emit(event_name: str, context: str) -> None:
    if not context.strip():
        return
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": event_name,
                "additionalContext": context,
            }
        },
        sys.stdout,
    )
    sys.stdout.write("\n")


def _clip(text: str, limit: int = MAX_BODY_CHARS) -> str:
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "…"


def _project_for(conn, cwd: Path):
    target = str(cwd.resolve())
    best = None
    for row in conn.execute("SELECT * FROM projects"):
        root = row["root"]
        if target == root or target.startswith(root.rstrip("/") + "/"):
            if best is None or len(root) > len(best["root"]):
                best = row
    return best


def _render(conn, project, cwd: Path) -> str:
    """Build the context block injected at session start."""
    from . import graph, memory

    lines: list[str] = []

    preferences = [
        m
        for m in memory.search(
            conn,
            project_id=None,
            include_global=True,
            kinds=["preference", "convention"],
            limit=MAX_PREFERENCES,
        )
        if m.project_id is None
    ]
    if preferences:
        lines.append("Standing preferences (apply everywhere):")
        for item in preferences:
            suffix = f" — {_clip(item.body)}" if item.body else ""
            lines.append(f"- {item.title}{suffix}")

    if project is None:
        if lines:
            lines.append("")
        lines.append(
            "This directory is not indexed. Call index_project to enable "
            "code-graph queries and project-scoped memory."
        )
        return "\n".join(lines)

    project_id = int(project["id"])
    notes = memory.search(
        conn, project_id=project_id, include_global=False, limit=MAX_PROJECT_NOTES
    )
    if notes:
        if lines:
            lines.append("")
        lines.append(f"Recorded for {project['name']}:")
        for item in notes:
            anchors = [a.qname or a.path for a in item.anchors]
            where = f" [{', '.join(anchors[:2])}]" if anchors else ""
            suffix = f" — {_clip(item.body)}" if item.body else ""
            lines.append(f"- ({item.kind}) {item.title}{where}{suffix}")

    overview = graph.architecture(conn, project_id)
    languages = ", ".join(
        f"{entry['lang']} ({entry['files']})" for entry in overview["languages"][:3]
    )
    if lines:
        lines.append("")
    lines.append(
        f"{project['name']}: {overview['totals']['files']} files, "
        f"{overview['totals']['nodes']} indexed definitions"
        + (f"; {languages}" if languages else "")
        + "."
    )
    lines.append(
        "Structural questions (who calls this, what breaks if I change it, how is "
        "this laid out) are answerable from the index — prefer those tools over "
        "grepping. Record decisions worth keeping with remember()."
    )
    return "\n".join(lines)


def session_start() -> int:
    """Inject preferences and project memory, and refresh a stale index."""
    from .db import connect
    from .index import index_project

    event = _read_event()
    cwd = Path(event.get("cwd") or Path.cwd())

    conn = connect()
    try:
        project = _project_for(conn, cwd)
        if project is not None:
            # Incremental: unchanged files are skipped by hash, so this is
            # milliseconds on an already-indexed tree. A project that has never
            # been indexed is left alone deliberately — a first full index of an
            # unknown repository is not something to run inside a session-start
            # hook the user is waiting on.
            try:
                index_project(conn, Path(project["root"]))
                project = _project_for(conn, cwd)
            except Exception:
                pass
        _emit("SessionStart", _render(conn, project, cwd))
    finally:
        conn.close()
    return 0


def refresh() -> int:
    """Re-index after edits so later queries reflect what just changed."""
    from .db import connect
    from .index import index_project

    event = _read_event()
    cwd = Path(event.get("cwd") or Path.cwd())

    conn = connect()
    try:
        project = _project_for(conn, cwd)
        if project is not None:
            index_project(conn, Path(project["root"]))
    finally:
        conn.close()
    return 0


HANDLERS = {"session-start": session_start, "refresh": refresh}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    handler = HANDLERS.get(args[0]) if args else None
    if handler is None:
        print(
            f"usage: recall-hook {{{'|'.join(HANDLERS)}}}",
            file=sys.stderr,
        )
        return 1
    try:
        return handler()
    except Exception as exc:  # never let a hook take the session down with it
        print(f"recall hook failed: {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
