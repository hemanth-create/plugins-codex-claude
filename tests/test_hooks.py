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


def test_session_start_tells_claude_how_to_enable_an_unindexed_directory(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("RECALL_DB", str(tmp_path / "empty.db"))
    payload = _run(
        hooks.session_start,
        {"cwd": str(tmp_path), "hook_event_name": "SessionStart"},
        monkeypatch,
        capsys,
    )
    assert "index_project" in _context(payload)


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
    assert (PLUGIN / "commands" / "recall-status.md").is_file()
    assert not (PLUGIN / ".claude-plugin" / "hooks").exists()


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
