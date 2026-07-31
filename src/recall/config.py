"""Filesystem locations and tunables.

Everything lives under one home directory so that a single database can answer
questions across every project you have ever indexed.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_HOME = "RECALL_HOME"
ENV_DB = "RECALL_DB"
ENV_NO_AUTO_INDEX = "RECALL_NO_AUTO_INDEX"

#: Ceiling for indexing a project automatically at session start. Past this the
#: first index is slow enough that it should be a decision, not a surprise.
AUTO_INDEX_MAX_FILES = 2000

#: Files that mark a directory as a bounded project. Without one of these an
#: unindexed directory is left alone -- starting a session in a home directory
#: should not kick off a walk of everything in it.
PROJECT_MARKERS = (
    ".git",
    "pyproject.toml",
    "setup.py",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "Gemfile",
    "composer.json",
    "mix.exs",
    "build.sbt",
    "CMakeLists.txt",
    "Makefile",
)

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


def auto_index_enabled() -> bool:
    """Whether a session may index an unseen project without being asked."""
    return os.environ.get(ENV_NO_AUTO_INDEX, "").strip().lower() not in {
        "1",
        "true",
        "yes",
    }


def project_root_for(path: Path) -> Path | None:
    """Nearest ancestor of `path` that looks like a self-contained project."""
    current = path.resolve()
    for candidate in [current, *current.parents]:
        if any((candidate / marker).exists() for marker in PROJECT_MARKERS):
            return candidate
    return None
