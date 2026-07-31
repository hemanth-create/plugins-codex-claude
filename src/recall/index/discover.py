"""File discovery: walk a project, honour ignore rules, hash contents."""

from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pathspec

from ..config import ALWAYS_SKIP_DIRS, MAX_PARSE_BYTES
from .languages import language_for_path

IGNORE_FILES = (".gitignore", ".recallignore")


@dataclass(slots=True)
class DiscoveredFile:
    path: str  # relative to project root, posix separators
    abs_path: Path
    lang: str
    size: int
    sha256: str
    parsable: bool


def _load_ignores(root: Path) -> pathspec.PathSpec:
    patterns: list[str] = []
    for name in IGNORE_FILES:
        candidate = root / name
        if candidate.is_file():
            try:
                patterns.extend(candidate.read_text(encoding="utf-8").splitlines())
            except OSError:
                continue
    # pathspec 1.x renamed the gitignore factory; 0.12 only knows the old name.
    for factory in ("gitignore", "gitwildmatch"):
        try:
            return pathspec.PathSpec.from_lines(factory, patterns)
        except (KeyError, LookupError, ValueError):
            continue
    return pathspec.PathSpec([])


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(131072), b""):
            digest.update(block)
    return digest.hexdigest()


def git_head(root: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _candidates(root: Path) -> Iterator[tuple[Path, str, str]]:
    """Yield (absolute path, relative path, language) for indexable files."""
    ignores = _load_ignores(root)

    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        dirnames[:] = [
            d
            for d in dirnames
            if d not in ALWAYS_SKIP_DIRS
            and not ignores.match_file(
                (current / d).relative_to(root).as_posix() + "/"
            )
        ]

        for filename in filenames:
            abs_path = current / filename
            if abs_path.is_symlink():
                continue
            rel = abs_path.relative_to(root).as_posix()
            if ignores.match_file(rel):
                continue
            lang = language_for_path(rel)
            if lang is not None:
                yield abs_path, rel, lang


def count_candidates(root: Path, cap: int) -> int:
    """Count indexable files, stopping once `cap` is exceeded.

    Used to size a directory before deciding whether to index it automatically.
    Deliberately does not hash anything -- hashing is the expensive part of
    discovery, and the answer here is only ever "small enough or not".
    """
    total = 0
    for _ in _candidates(root.resolve()):
        total += 1
        if total > cap:
            break
    return total


def discover(root: Path) -> list[DiscoveredFile]:
    """Walk `root` and return every file we know how to record."""
    root = root.resolve()
    found: list[DiscoveredFile] = []

    for abs_path, rel, lang in _candidates(root):
        try:
            size = abs_path.stat().st_size
            digest = hash_file(abs_path)
        except OSError:
            continue
        found.append(
            DiscoveredFile(
                path=rel,
                abs_path=abs_path,
                lang=lang,
                size=size,
                sha256=digest,
                parsable=size <= MAX_PARSE_BYTES,
            )
        )

    found.sort(key=lambda f: f.path)
    return found
