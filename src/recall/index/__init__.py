"""Codebase indexing: discovery, parsing, and graph construction."""

from .pipeline import IndexStats, ensure_project, index_project, resolve_edges

__all__ = ["IndexStats", "ensure_project", "index_project", "resolve_edges"]
