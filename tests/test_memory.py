"""Remembered knowledge: scoping, search, anchors, lifecycle."""

from __future__ import annotations

import pytest

from recall import memory
from recall.index import ensure_project
from recall.memory.store import Anchor


@pytest.fixture
def scopes(conn, tmp_path):
    alpha = ensure_project(conn, tmp_path / "alpha")
    beta = ensure_project(conn, tmp_path / "beta")
    return conn, alpha, beta


def test_rejects_unknown_kind(conn):
    with pytest.raises(ValueError):
        memory.remember(conn, kind="vibes", title="nope")


def test_rejects_empty_title(conn):
    with pytest.raises(ValueError):
        memory.remember(conn, kind="fact", title="   ")


def test_global_memories_surface_in_every_project(scopes):
    conn, alpha, beta = scopes
    memory.remember(
        conn, kind="preference", title="Prefer composition over inheritance", tags=["style"]
    )
    memory.remember(conn, kind="decision", title="Alpha uses Postgres", project_id=alpha)

    in_beta = {m.title for m in memory.search(conn, project_id=beta)}
    assert "Prefer composition over inheritance" in in_beta
    assert "Alpha uses Postgres" not in in_beta


def test_project_only_excludes_global(scopes):
    conn, alpha, _ = scopes
    memory.remember(conn, kind="preference", title="Global thing")
    memory.remember(conn, kind="decision", title="Alpha thing", project_id=alpha)

    titles = {
        m.title for m in memory.search(conn, project_id=alpha, include_global=False)
    }
    assert titles == {"Alpha thing"}


def test_cross_project_search_finds_other_projects(scopes):
    conn, alpha, beta = scopes
    memory.remember(
        conn,
        kind="gotcha",
        title="Timezone bug in invoice export",
        body="UTC offsets were applied twice",
        project_id=alpha,
    )
    found = memory.search(conn, query="timezone invoice", project_id=None)
    assert [m.title for m in found] == ["Timezone bug in invoice export"]


def test_search_matches_body_text(scopes):
    conn, alpha, _ = scopes
    memory.remember(
        conn,
        kind="decision",
        title="Auth approach",
        body="We rejected refresh token rotation because our clients cannot retry",
        project_id=alpha,
    )
    assert memory.search(conn, query="rotation", project_id=alpha)


def test_search_tolerates_fts_operators(scopes):
    """Raw user text can contain FTS syntax; it must not raise."""
    conn, alpha, _ = scopes
    memory.remember(conn, kind="fact", title="Uses OR mapping", project_id=alpha)
    assert memory.search(conn, query='NOT ( "unbalanced', project_id=alpha) is not None


def test_pinned_memories_come_first(scopes):
    conn, alpha, _ = scopes
    memory.remember(conn, kind="fact", title="ordinary", project_id=alpha, importance=5)
    memory.remember(conn, kind="fact", title="pinned", project_id=alpha, pinned=True, importance=1)

    results = memory.search(conn, project_id=alpha)
    assert results[0].title == "pinned"


def test_anchor_binds_memory_to_code(scopes):
    conn, alpha, _ = scopes
    memory.remember(
        conn,
        kind="decision",
        title="Session refresh is deliberately not rotated",
        project_id=alpha,
        anchors=[Anchor(qname="auth.session.refresh_token")],
    )
    found = memory.for_code(conn, alpha, qname="auth.session.refresh_token")
    assert [m.title for m in found] == ["Session refresh is deliberately not rotated"]


def test_anchor_matches_by_prefix(scopes):
    """Asking about a class surfaces decisions recorded on its methods."""
    conn, alpha, _ = scopes
    memory.remember(
        conn,
        kind="gotcha",
        title="Method needs the lock held",
        project_id=alpha,
        anchors=[Anchor(qname="db.Pool.acquire")],
    )
    assert memory.for_code(conn, alpha, qname="db.Pool")


def test_anchor_survives_reindex(indexed):
    """Anchors key off qualified names, not node ids, so they outlive re-indexing."""
    from recall.index import index_project

    conn, project, _ = indexed
    project_id = ensure_project(conn, project)
    memory.remember(
        conn,
        kind="decision",
        title="helper doubles on purpose",
        project_id=project_id,
        anchors=[Anchor(qname="pkg.app.helper")],
    )

    index_project(conn, project, force=True)

    assert [m.title for m in memory.for_code(conn, project_id, qname="pkg.app.helper")] == [
        "helper doubles on purpose"
    ]


def test_supersede_retires_the_old_memory(scopes):
    conn, alpha, _ = scopes
    first = memory.remember(conn, kind="decision", title="Use REST", project_id=alpha)
    memory.remember(
        conn, kind="decision", title="Use gRPC", project_id=alpha, supersedes_id=first
    )

    titles = {m.title for m in memory.search(conn, project_id=alpha)}
    assert titles == {"Use gRPC"}
    assert memory.get(conn, first).status == "superseded"


def test_forget_archives_then_hard_deletes(scopes):
    conn, alpha, _ = scopes
    mid = memory.remember(conn, kind="todo", title="Clean up logging", project_id=alpha)

    assert memory.forget(conn, mid)
    assert memory.get(conn, mid).status == "archived"
    assert not memory.search(conn, project_id=alpha)

    assert memory.forget(conn, mid, hard=True)
    assert memory.get(conn, mid) is None


def test_update_reindexes_search_text(scopes):
    conn, alpha, _ = scopes
    mid = memory.remember(conn, kind="fact", title="placeholder", project_id=alpha)
    memory.update(conn, mid, title="Kafka retention is seven days")

    assert memory.search(conn, query="kafka retention", project_id=alpha)
    assert not memory.search(conn, query="placeholder", project_id=alpha)


def test_tags_are_normalised_and_searchable(scopes):
    conn, alpha, _ = scopes
    memory.remember(
        conn, kind="convention", title="Tabs never", project_id=alpha, tags=["Style", " STYLE "]
    )
    results = memory.search(conn, project_id=alpha, tags=["style"])
    assert len(results) == 1
    assert results[0].tags == ["style"]
