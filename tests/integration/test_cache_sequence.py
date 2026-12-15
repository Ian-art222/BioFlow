"""Deterministic edits, cache misses, and fresh read-only sessions."""

import random

import pytest

from bioflow.core.errors import ConflictError
from bioflow.runtime import Session
from bioflow.services import context, nodes, overview, warm_cache
from tests.conftest import make_run


def snapshot(s):
    return (
        context.get_context(s, detail="index", top_k=3),
        overview.dashboard(s, summary=True),
        overview._graph(s, s.revision)["edges"],
    )


def test_disabling_projections_bypasses_saved_and_process_caches(session, qc_chain, monkeypatch):
    warm_cache.warm(session)
    expected = snapshot(session)
    monkeypatch.setenv("BIOFLOW_QUERY_CACHE", "0")
    assert warm_cache.read(session, "graph") is None
    assert warm_cache.live(session, "inventory") is None
    assert snapshot(session) == expected
    assert overview._graph(session, session.revision) is not overview._graph(
        session, session.revision
    )


def test_seeded_edits_and_reopens(session, qc_chain, monkeypatch):
    rng = random.Random(20261214)
    warm_cache.warm(session)
    extra = []
    for step in range(24):
        before = context.get_context(session, detail="index", top_k=1)
        op = rng.choice(["add", "delete", "validate", "add"])
        if op == "validate":
            nodes.set_validation_status(
                session, qc_chain["cluster"], rng.choice(["passed", "failed"])
            )
        elif op == "delete" and extra:
            # Only synthetic leaves, with no files, plans, branches or checkpoints.
            rid = extra.pop(rng.randrange(len(extra)))
            with session.write() as tx:
                tx.conn.execute("DELETE FROM run_dependencies WHERE child_run_id=?", (rid,))
                tx.conn.execute("DELETE FROM run_artifact_refs WHERE run_id=?", (rid,))
                tx.conn.execute("DELETE FROM runs WHERE id=?", (rid,))
                session.event(tx, "test_leaf_removed", target_id=rid)
        else:
            extra.append(make_run(session, qc_chain["node_qc"], inputs=[qc_chain["qc"]]))
        if session.revision != int(before["next_cursor"].split(".")[0]):
            with pytest.raises(ConflictError):
                context.get_context(session, detail="index", top_k=1, cursor=before["next_cursor"])
        if step % 3 == 0:
            warm_cache.warm(session, incremental=True)
        if step % 7 == 0:
            with session.write(bump_revision=False) as tx:
                tx.conn.execute(
                    "UPDATE context_index_meta SET value='bad' WHERE key GLOB 'warm:*:summary:*'"
                )
                session.event(tx, "synthetic_unknown")
        with Session.open(project=session.root, read_only=True) as reader:
            hot = snapshot(reader)
        with monkeypatch.context() as m:
            m.setenv("BIOFLOW_QUERY_CACHE", "0")
            with Session.open(project=session.root, read_only=True) as fresh:
                assert snapshot(fresh) == hot, (step, op)
