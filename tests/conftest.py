from __future__ import annotations

from pathlib import Path

import pytest

from recall.db import connect
from recall.index import index_project

PY_APP = '''
"""A tiny app used to exercise the indexer."""
import os
import sqlite3


class Store:
    """Holds things."""

    def open(self, name):
        return sqlite3.connect(name)

    def load(self, key):
        return self.open("db").execute(key)


def helper(value):
    return value * 2


def entrypoint():
    store = Store()
    data = store.load("select 1")
    return helper(data)


def orphan():
    """Nothing calls this."""
    return os.environ.get("NOPE")
'''

TS_APP = """
export class Widget {
  render(): string {
    return format("x");
  }
}

export function format(input: string): string {
  return input.trim();
}

const handler = async () => {
  return new Widget().render();
};
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "demo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "app.py").write_text(PY_APP)
    (root / "pkg" / "widget.ts").write_text(TS_APP)
    (root / "README.md").write_text("# demo\n")
    (root / ".gitignore").write_text("ignored/\n")
    (root / "ignored").mkdir()
    (root / "ignored" / "skip.py").write_text("def never_indexed(): pass\n")
    return root


@pytest.fixture
def conn(tmp_path: Path):
    connection = connect(tmp_path / "test.db")
    yield connection
    connection.close()


@pytest.fixture
def indexed(conn, project: Path):
    stats = index_project(conn, project)
    return conn, project, stats
