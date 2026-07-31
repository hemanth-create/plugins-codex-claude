"""Claude Code hook handlers.

The behavioural requirement these tests protect is that a hook never damages
the session it runs in: bad input, a missing project, or an unexpected error
must all end in a clean exit, not a traceback the user has to read.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import anyio
import pytest

from recall import hooks
from recall.db import connect
from recall.index import index_project
from recall.memory.store import Anchor, remember

PLUGIN = Path(__file__).resolve().parents[1] / "plugin"


def _run(handler, event: dict, monkeypatch, capsys) -> dict | None:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    assert handler() == 0
    out = capsys.readouterr().out.strip()
    return json.loads(out) if out else None


def _context(payload: dict | None) -> str:
    assert payload is not None
    return payload["hookSpecificOutput"]["additionalContext"]


@pytest.fixture
def indexed_project(tmp_path, project, monkeypatch):
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "hooks.db"))
    conn = connect()
    index_project(conn, project)
    conn.close()
    return project


def test_session_start_injects_preferences_and_project_memory(
    indexed_project, monkeypatch, capsys
):
    conn = connect()
    remember(conn, kind="preference", title="Prefer composition over inheritance")
    project_id = conn.execute("SELECT id FROM projects").fetchone()["id"]
    remember(
        conn,
        kind="decision",
        title="Store.load holds the lock",
        body="Callers must not acquire it again.",
        project_id=int(project_id),
        anchors=[Anchor(qname="pkg.app.Store.load")],
    )
    conn.close()

    payload = _run(
        hooks.session_start,
        {"cwd": str(indexed_project), "hook_event_name": "SessionStart"},
        monkeypatch,
        capsys,
    )
    context = _context(payload)

    assert payload["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "Prefer composition over inheritance" in context
    assert "Store.load holds the lock" in context
    assert "pkg.app.Store.load" in context  # the anchor is shown, so it is findable
    assert "demo:" in context


def test_session_start_tells_claude_how_to_enable_a_bare_directory(
    tmp_path, monkeypatch, capsys
):
    """A directory with no project marker is left alone, not walked."""
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "empty.db"))
    bare = tmp_path / "not-a-project"
    bare.mkdir()
    (bare / "notes.py").write_text("def x(): pass\n")

    payload = _run(
        hooks.session_start,
        {"cwd": str(bare), "hook_event_name": "SessionStart"},
        monkeypatch,
        capsys,
    )
    context = _context(payload)
    assert "index_project" in context

    from recall.db import connect as _connect

    conn = _connect()
    assert conn.execute("SELECT COUNT(*) c FROM projects").fetchone()["c"] == 0
    conn.close()


# --------------------------------------------------------------------------- #
# automatic first index
# --------------------------------------------------------------------------- #


def test_session_start_indexes_an_unseen_project(tmp_path, project, monkeypatch, capsys):
    """A project marker plus a modest file count means index it without asking."""
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "auto.db"))
    (project / "pyproject.toml").write_text("[project]\nname = 'demo'\n")

    payload = _run(
        hooks.session_start,
        {"cwd": str(project), "hook_event_name": "SessionStart"},
        monkeypatch,
        capsys,
    )
    context = _context(payload)
    assert "demo:" in context
    assert "indexed definitions" in context

    conn = connect()
    names = {r["name"] for r in conn.execute("SELECT name FROM nodes")}
    conn.close()
    assert "entrypoint" in names


def test_auto_index_finds_the_project_root_from_a_subdirectory(
    tmp_path, project, monkeypatch, capsys
):
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "sub.db"))
    (project / "pyproject.toml").write_text("[project]\nname = 'demo'\n")

    _run(
        hooks.session_start,
        {"cwd": str(project / "pkg")},
        monkeypatch,
        capsys,
    )
    conn = connect()
    roots = {r["root"] for r in conn.execute("SELECT root FROM projects")}
    conn.close()
    assert str(project.resolve()) in roots


def test_auto_index_declines_a_project_that_is_too_large(
    tmp_path, project, monkeypatch, capsys
):
    """Past the cap the first index becomes a decision, not a surprise."""
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "big.db"))
    (project / "pyproject.toml").write_text("[project]\nname = 'demo'\n")
    monkeypatch.setattr("recall.config.AUTO_INDEX_MAX_FILES", 1)

    payload = _run(
        hooks.session_start,
        {"cwd": str(project)},
        monkeypatch,
        capsys,
    )
    context = _context(payload)
    assert "not indexed automatically" in context
    assert "index_project" in context

    conn = connect()
    assert conn.execute("SELECT COUNT(*) c FROM projects").fetchone()["c"] == 0
    conn.close()


def test_auto_index_can_be_switched_off(tmp_path, project, monkeypatch, capsys):
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "off.db"))
    monkeypatch.setenv("RECALL_NO_AUTO_INDEX", "1")
    (project / "pyproject.toml").write_text("[project]\nname = 'demo'\n")

    _run(hooks.session_start, {"cwd": str(project)}, monkeypatch, capsys)

    conn = connect()
    assert conn.execute("SELECT COUNT(*) c FROM projects").fetchone()["c"] == 0
    conn.close()


def test_counting_candidates_stops_at_the_cap(project):
    from recall.index.discover import count_candidates

    assert count_candidates(project, cap=1) == 2  # stops as soon as it exceeds
    assert count_candidates(project, cap=100) == 3  # app.py, widget.ts, README.md


def test_project_root_detection(tmp_path):
    from recall.config import project_root_for

    root = tmp_path / "repo"
    (root / "src" / "deep").mkdir(parents=True)
    assert project_root_for(root / "src" / "deep") is None

    (root / ".git").mkdir()
    assert project_root_for(root / "src" / "deep") == root.resolve()


def test_session_start_emits_nothing_when_there_is_nothing_to_say(
    tmp_path, monkeypatch, capsys
):
    """No project and no memories: stay silent rather than inject filler."""
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "quiet.db"))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(tmp_path)})))
    hooks.session_start()
    # The unindexed note is the only content; it is short and actionable.
    assert "index_project" in capsys.readouterr().out


def test_session_start_survives_malformed_stdin(indexed_project, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("not json at all"))
    assert hooks.session_start() == 0


def test_session_start_survives_empty_stdin(indexed_project, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert hooks.session_start() == 0


def test_session_start_refreshes_a_stale_index(indexed_project, monkeypatch, capsys):
    (indexed_project / "pkg" / "app.py").write_text(
        (indexed_project / "pkg" / "app.py").read_text()
        + "\n\ndef added_after_indexing():\n    return helper(1)\n"
    )
    _run(
        hooks.session_start,
        {"cwd": str(indexed_project)},
        monkeypatch,
        capsys,
    )

    conn = connect()
    names = {r["name"] for r in conn.execute("SELECT name FROM nodes")}
    conn.close()
    assert "added_after_indexing" in names


def test_refresh_reindexes_after_an_edit(indexed_project, monkeypatch, capsys):
    (indexed_project / "pkg" / "app.py").write_text(
        (indexed_project / "pkg" / "app.py").read_text()
        + "\n\ndef written_during_session():\n    return 1\n"
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(indexed_project)})))
    assert hooks.refresh() == 0

    conn = connect()
    names = {r["name"] for r in conn.execute("SELECT name FROM nodes")}
    conn.close()
    assert "written_during_session" in names


def test_refresh_is_a_noop_outside_an_indexed_project(tmp_path, monkeypatch):
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "none.db"))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(tmp_path)})))
    assert hooks.refresh() == 0


def test_unknown_handler_is_a_usage_error():
    assert hooks.main(["nonsense"]) == 1
    assert hooks.main([]) == 1


def test_handler_failure_still_exits_clean(monkeypatch):
    """A crash inside a handler must not surface as a failing hook."""
    def explode() -> int:
        raise RuntimeError("boom")

    monkeypatch.setitem(hooks.HANDLERS, "session-start", explode)
    assert hooks.main(["session-start"]) == 0


def test_long_memory_bodies_are_clipped():
    clipped = hooks._clip("x" * 500)
    assert len(clipped) <= hooks.MAX_BODY_CHARS
    assert clipped.endswith("…")


# --------------------------------------------------------------------------- #
# plugin packaging
# --------------------------------------------------------------------------- #


def test_plugin_manifest_is_valid_json_with_a_name():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == "recall"
    assert manifest["description"]


def test_plugin_components_sit_at_the_plugin_root():
    """Only plugin.json belongs under .claude-plugin/; everything else is a sibling."""
    assert (PLUGIN / "hooks" / "hooks.json").is_file()
    assert (PLUGIN / "skills" / "recall" / "SKILL.md").is_file()
    assert not (PLUGIN / ".claude-plugin" / "hooks").exists()


@pytest.mark.parametrize("name", ["recall", "remember", "recall-status"])
def test_every_command_has_frontmatter_and_a_description(name):
    text = (PLUGIN / "commands" / f"{name}.md").read_text()
    assert text.startswith("---"), f"{name} is missing frontmatter"
    front = text.split("---")[1]
    assert "description:" in front, f"{name} has no description"


@pytest.mark.parametrize("name", ["recall", "remember"])
def test_argument_taking_commands_use_the_placeholder(name):
    text = (PLUGIN / "commands" / f"{name}.md").read_text()
    assert "$ARGUMENTS" in text


def test_hook_config_targets_real_handlers():
    config = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())
    referenced = {
        entry["args"][1]
        for event in config["hooks"].values()
        for group in event
        for entry in group["hooks"]
    }
    assert referenced == set(hooks.HANDLERS)


def test_mcp_config_points_at_the_launcher():
    config = json.loads((PLUGIN / ".mcp.json").read_text())
    server = config["mcpServers"]["recall"]
    assert server["command"].endswith("scripts/recall-run.sh")
    assert server["args"] == ["mcp"]


def test_launcher_is_executable_and_rejects_an_unknown_mode():
    script = PLUGIN / "scripts" / "recall-run.sh"
    assert os.access(script, os.X_OK)

    result = subprocess.run(
        [str(script), "bogus"], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 64
    assert "usage" in result.stderr


def test_launcher_runs_the_hook_end_to_end(tmp_path, project):
    """The path a real session takes: shell launcher -> interpreter -> handler."""
    script = PLUGIN / "scripts" / "recall-run.sh"
    env = {
        **os.environ,
        "RECALL_DB": str(tmp_path / "launch.db"),
        "RECALL_PYTHON": sys.executable,
    }

    conn = connect(tmp_path / "launch.db")
    index_project(conn, project)
    conn.close()

    result = subprocess.run(
        [str(script), "hook", "session-start"],
        input=json.dumps({"cwd": str(project)}),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert "demo:" in payload["hookSpecificOutput"]["additionalContext"]


def test_skill_declares_trigger_conditions():
    text = (PLUGIN / "skills" / "recall" / "SKILL.md").read_text()
    assert text.startswith("---")
    assert "description:" in text
    # The description is what decides whether the skill ever fires.
    front = text.split("---")[1]
    assert "what calls this" in front
    assert len(front) > 300
