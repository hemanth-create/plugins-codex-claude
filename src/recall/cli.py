"""Command line interface.

Mirrors what the MCP server exposes, so anything an agent can ask for you can
also check by hand -- which is the difference between trusting the index and
hoping.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import __version__, graph, memory
from .db import connect
from .index import index_project
from .memory.store import KINDS, Anchor


def resolve_project(conn: sqlite3.Connection, path: Path | None = None) -> sqlite3.Row | None:
    """Find the indexed project containing `path` (deepest root wins)."""
    target = str((path or Path.cwd()).resolve())
    best = None
    for row in conn.execute("SELECT * FROM projects"):
        root = row["root"]
        if target == root or target.startswith(root.rstrip("/") + "/"):
            if best is None or len(root) > len(best["root"]):
                best = row
    return best


def _require_project(conn: sqlite3.Connection, args) -> sqlite3.Row:
    if getattr(args, "project", None):
        row = conn.execute(
            "SELECT * FROM projects WHERE name = ? OR root = ?", (args.project, args.project)
        ).fetchone()
        if row is None:
            sys.exit(f"no indexed project named {args.project!r}; try `recall projects`")
        return row
    row = resolve_project(conn)
    if row is None:
        sys.exit("no indexed project covers this directory; run `recall index` first")
    return row


def _emit(data, as_json: bool, render) -> None:
    if as_json:
        print(json.dumps(data, indent=2))
    else:
        render(data)


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #


def cmd_index(conn, args) -> None:
    root = Path(args.path).resolve()
    if not root.is_dir():
        sys.exit(f"{root} is not a directory")
    stats = index_project(conn, root, name=args.name, force=args.force)
    if args.json:
        print(json.dumps(stats.__dict__, indent=2, default=str))
        return
    print(f"indexed {root}")
    print(f"  {stats.summary()}")
    if stats.files_removed:
        print(f"  {stats.files_removed} removed file(s) pruned")
    for problem in stats.errors[:10]:
        print(f"  ! {problem}", file=sys.stderr)


def cmd_projects(conn, args) -> None:
    rows = [dict(r) for r in conn.execute("SELECT * FROM projects ORDER BY name")]
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        print("nothing indexed yet; run `recall index`")
        return
    for row in rows:
        print(f"{row['name']}  {row['root']}")
        print(
            f"  {row['file_count']} files, {row['node_count']} nodes, "
            f"{row['edge_count']} edges, indexed {row['last_indexed_at']}"
        )


def cmd_search(conn, args) -> None:
    project = None if args.all else _require_project(conn, args)
    results = graph.search_nodes(
        conn,
        query=args.query,
        project_id=None if project is None else int(project["id"]),
        kinds=args.kind or None,
        path_like=args.path or "",
        limit=args.limit,
    )
    _emit(results, args.json, _render_nodes)


def _render_nodes(results: list[dict]) -> None:
    if not results:
        print("no matches")
        return
    for item in results:
        print(f"{item['kind']:9} {item['qname']}")
        print(f"          {item['path']}:{item['lines'][0]}")


def cmd_trace(conn, args) -> None:
    project = _require_project(conn, args)
    result = graph.trace(
        conn, int(project["id"]), args.qname, direction=args.direction, depth=args.depth
    )
    _emit(result, args.json, _render_trace)


def _render_trace(result: dict) -> None:
    if "error" in result:
        sys.exit(result["error"])
    root = result["root"]
    print(f"{root['kind']} {root['qname']}  ({root['path']}:{root['lines'][0]})")
    for label in ("callers", "callees"):
        levels = result.get(label) or []
        if not levels:
            continue
        arrow = "<-" if label == "callers" else "->"
        print(f"\n{label}:")
        for level in levels:
            for node in level["nodes"]:
                pad = "  " * level["level"]
                print(f"{pad}{arrow} {node['qname']}  ({node['confidence']})")
    if result.get("unresolved_calls"):
        print("\nleaves the project:")
        for target in result["unresolved_calls"]:
            print(f"  -> {target}")


def cmd_show(conn, args) -> None:
    project = _require_project(conn, args)
    result = graph.snippet(conn, int(project["id"]), args.qname, context=args.context)
    if "error" in result:
        sys.exit(result["error"])
    if args.json:
        print(json.dumps(result, indent=2))
        return
    print(f"# {result['qname']}  {result['path']}:{result['shown_lines'][0]}")
    print(result["source"])


def cmd_arch(conn, args) -> None:
    project = _require_project(conn, args)
    result = graph.architecture(conn, int(project["id"]))
    _emit(result, args.json, _render_arch)


def _render_arch(result: dict) -> None:
    print(f"{result['project']}  {result['root']}")
    totals = result["totals"]
    print(f"  {totals['files']} files, {totals['nodes']} nodes, {totals['edges']} edges")
    print(f"  indexed {result['last_indexed_at']}")
    if result["languages"]:
        print("\nlanguages:")
        for lang in result["languages"][:8]:
            print(f"  {lang['lang']:12} {lang['files']:4} files  {lang['loc']:7} loc")
    if result["hotspots"]:
        print("\nmost called:")
        for spot in result["hotspots"][:10]:
            print(f"  {spot['callers']:4}x  {spot['qname']}")


def cmd_impact(conn, args) -> None:
    project = _require_project(conn, args)
    result = graph.impact(conn, int(project["id"]), args.paths, depth=args.depth)
    _emit(result, args.json, _render_impact)


def _render_impact(result: dict) -> None:
    print(f"changed: {len(result['changed'])} symbol(s)")
    for item in result["changed"][:20]:
        print(f"  {item['qname']}")
    print(f"\naffected: {len(result['affected'])} symbol(s)  risk={result.get('risk')}")
    for item in result["affected"][:30]:
        print(f"  {item['qname']}  ({item['path']})")


def cmd_dead(conn, args) -> None:
    project = _require_project(conn, args)
    results = graph.dead_code(conn, int(project["id"]), limit=args.limit)
    if args.json:
        print(json.dumps(results, indent=2))
        return
    if not results:
        print("nothing obviously unreferenced")
        return
    print("no callers found in this project (entry points and dynamic calls appear here too):")
    _render_nodes(results)


def cmd_remember(conn, args) -> None:
    project_id = None
    if not getattr(args, "global_scope", False):
        project = resolve_project(conn)
        if project is None:
            sys.exit(
                "no indexed project covers this directory; "
                "run `recall index` or pass --global"
            )
        project_id = int(project["id"])

    anchors = [
        Anchor(qname=a, path="") if not a.endswith((".py", ".ts", ".go", ".rs", ".js"))
        else Anchor(qname="", path=a)
        for a in (args.anchor or [])
    ]
    memory_id = memory.remember(
        conn,
        kind=args.kind,
        title=args.title,
        body=args.body or "",
        project_id=project_id,
        tags=args.tag or [],
        anchors=anchors,
        importance=args.importance,
        pinned=args.pin,
        source="cli",
    )
    print(f"remembered #{memory_id} ({args.kind}, {'global' if project_id is None else 'project'})")


def cmd_memories(conn, args) -> None:
    project = None if args.all else resolve_project(conn)
    results = memory.search(
        conn,
        query=args.query or "",
        project_id=None if project is None else int(project["id"]),
        include_global=not args.project_only,
        kinds=args.kind or None,
        tags=args.tag or None,
        limit=args.limit,
    )
    if args.json:
        print(json.dumps([m.to_dict() for m in results], indent=2))
        return
    if not results:
        print("nothing remembered that matches")
        return
    for item in results:
        pin = "*" if item.pinned else " "
        print(f"{pin}#{item.id} [{item.kind}] {item.title}   ({item.project_name or 'global'})")
        if item.body:
            print(f"    {item.body.splitlines()[0][:100]}")
        if item.tags:
            print(f"    tags: {', '.join(item.tags)}")
        for anchor in item.anchors:
            print(f"    @ {anchor.qname or anchor.path}")


def cmd_why(conn, args) -> None:
    """Memories anchored at a symbol or file."""
    project = _require_project(conn, args)
    results = memory.for_code(
        conn, int(project["id"]), qname=args.target, path=args.target
    )
    if args.json:
        print(json.dumps([m.to_dict() for m in results], indent=2))
        return
    if not results:
        print(f"nothing recorded about {args.target}")
        return
    for item in results:
        print(f"#{item.id} [{item.kind}] {item.title}")
        if item.body:
            print(f"    {item.body}")


def cmd_forget(conn, args) -> None:
    if memory.forget(conn, args.id, hard=args.hard):
        print(f"{'deleted' if args.hard else 'archived'} #{args.id}")
    else:
        sys.exit(f"no memory #{args.id}")


# --------------------------------------------------------------------------- #
# argument wiring
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recall", description="Persistent code and decision memory."
    )
    parser.add_argument("--version", action="version", version=f"recall {__version__}")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument("--db", help="database path (overrides RECALL_DB)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("index", help="index or re-index a project")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--name", help="project name (defaults to directory name)")
    p.add_argument("--force", action="store_true", help="re-parse unchanged files")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("projects", help="list indexed projects")
    p.set_defaults(func=cmd_projects)

    p = sub.add_parser("search", help="find definitions")
    p.add_argument("query")
    p.add_argument("--kind", action="append", help="filter by kind (repeatable)")
    p.add_argument("--path", help="restrict to paths containing this text")
    p.add_argument("--project")
    p.add_argument("--all", action="store_true", help="search every project")
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("trace", help="walk the call graph around a symbol")
    p.add_argument("qname")
    p.add_argument(
        "--direction", choices=("callers", "callees", "both"), default="both"
    )
    p.add_argument("--depth", type=int, default=2)
    p.add_argument("--project")
    p.set_defaults(func=cmd_trace)

    p = sub.add_parser("show", help="print a symbol's source")
    p.add_argument("qname")
    p.add_argument("--context", type=int, default=0)
    p.add_argument("--project")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("arch", help="codebase overview")
    p.add_argument("--project")
    p.set_defaults(func=cmd_arch)

    p = sub.add_parser("impact", help="what else is affected if these files change")
    p.add_argument("paths", nargs="+")
    p.add_argument("--depth", type=int, default=2)
    p.add_argument("--project")
    p.set_defaults(func=cmd_impact)

    p = sub.add_parser("dead", help="definitions with no callers in the project")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--project")
    p.set_defaults(func=cmd_dead)

    p = sub.add_parser("remember", help="store a decision, preference, or gotcha")
    p.add_argument("title")
    p.add_argument("--kind", choices=KINDS, default="decision")
    p.add_argument("--body", help="the reasoning behind it")
    p.add_argument("--tag", action="append")
    p.add_argument(
        "--anchor", action="append", help="qualified name or file path to attach to"
    )
    p.add_argument("--importance", type=int, default=3, choices=range(1, 6))
    p.add_argument("--pin", action="store_true", help="always surface this")
    p.add_argument(
        "--global", dest="global_scope", action="store_true",
        help="applies to every project, not just this one",
    )
    p.set_defaults(func=cmd_remember)

    p = sub.add_parser("memories", help="search remembered knowledge")
    p.add_argument("query", nargs="?")
    p.add_argument("--kind", action="append", choices=KINDS)
    p.add_argument("--tag", action="append")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--all", action="store_true", help="every project at once")
    p.add_argument(
        "--project-only", action="store_true", help="exclude global memories"
    )
    p.set_defaults(func=cmd_memories)

    p = sub.add_parser("why", help="what is recorded about a symbol or file")
    p.add_argument("target", help="qualified name or path")
    p.add_argument("--project")
    p.set_defaults(func=cmd_why)

    p = sub.add_parser("forget", help="archive or delete a memory")
    p.add_argument("id", type=int)
    p.add_argument("--hard", action="store_true", help="delete instead of archive")
    p.set_defaults(func=cmd_forget)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    conn = connect(args.db)
    try:
        args.func(conn, args)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
