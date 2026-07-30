"""Filesystem locations and tunables.

Everything lives under one home directory so that a single database can answer
questions across every project you have ever indexed.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_HOME = "RECALL_HOME"
ENV_DB = "RECALL_DB"

#: Files larger than this are recorded but not parsed. Generated bundles and
#: vendored blobs are the usual offenders and they poison the graph.
MAX_PARSE_BYTES = 2 * 1024 * 1024

#: Directory names that are never worth walking into.
ALWAYS_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".recall",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        "vendor",
        ".next",
        ".nuxt",
        ".gradle",
        "Pods",
        ".terraform",
    }
)


def home() -> Path:
    """Root directory for all Recall state."""
    override = os.environ.get(ENV_HOME)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".recall"


def db_path() -> Path:
    """Path to the single cross-project database."""
    override = os.environ.get(ENV_DB)
    if override:
        return Path(override).expanduser()
    return home() / "recall.db"


def log_path() -> Path:
    return home() / "logs" / "recall.log"
