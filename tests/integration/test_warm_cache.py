import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from bioflow.core.errors import ConflictError
from bioflow.services import context, discovery, overview, warm_cache
from bioflow.storage.repositories import Repository


def test_separate_process_warms_without_changing_read_results(session, qc_chain, monkeypatch):
    def collect():
        return [
            overview.dashboard(session),
            overview.health_report(session),
            discovery.changes(session),
            context.get_context(session, detail="task"),
            context.get_context(session, detail="full", include_history=True),
        ]

    before = collect()
    rev = session.revision
    result = subprocess.check_output(
        [
            sys.executable,
            "-m",
            "bioflow.cli.main",
            "--project",
            str(session.root),
            "--json",
            "index",
            "warm",
        ],
        env={**os.environ, "PYTHONPATH": str(Path.cwd() / "src")},
    )
    assert set(json.loads(result)["data"]["stored"]) == {
        "graph",
        "issues",
        "inventory",
        "candidates",
        "summary",
    }
    assert session.revision == rev
    with monkeypatch.context() as m:
        for name in (
            "graph_nodes",
            "context_candidates",
            "inventory_baseline",
            "dependency_edges",
            "unlinked_inputs",
        ):
            m.setattr(Repository, name, lambda *a, **kw: pytest.fail("unexpected rebuild"))
        assert collect() == before
        (session.root / "1.数据质控/4.Result/qc_v1.rds").write_text("changed")
        assert overview.health_report(session)["by_code"]["file_modified"] == 1
    with session.write() as tx:
        Repository(tx.conn).update_run(qc_chain["qc"], validity="invalidated")
        session.event(tx, "change")
    assert warm_cache.read(session, "graph") is None
    assert "unusable_parent" in overview.health_report(session)["by_code"]


def test_cache_bound_to_events_and_rollback(session, qc_chain):
    warm_cache.warm(session)
    assert warm_cache.read(session, "issues") is not None
    with pytest.raises(RuntimeError):
        with session.write() as tx:
            assert warm_cache.read(session, "graph") is None
            Repository(tx.conn).update_run(qc_chain["qc"], validity="invalidated")
            assert "unusable_parent" in overview.health_report(session)["by_code"]
            raise RuntimeError
    assert warm_cache.read(session, "graph")
    with session.write(bump_revision=False) as tx:
        session.event(tx, "bookkeeping")
    assert warm_cache.read(session, "graph") is None


def test_bad_data_miss_and_explicit_clear(session, qc_chain, cli_env):
    report = overview.health_report(session)
    warm_cache.warm(session)
    with session.write(bump_revision=False) as tx:
        tx.conn.execute("UPDATE context_index_meta SET value='bad' WHERE key LIKE 'warm:%'")
        session.event(tx, "synthetic_corruption")
    assert warm_cache.read(session, "issues") is None
    assert overview.health_report(session) == report
    warm_cache.warm(session)
    assert cli_env("index", "warm", "--clear").exit_code == 0
    assert warm_cache.read(session, "inventory") is None
    assert not session.db.connection.execute(
        "SELECT 1 FROM context_index_meta WHERE key LIKE 'warm:%'"
    ).fetchone()


def test_reject_raced_build(session, qc_chain, monkeypatch):
    original = Repository.inventory_baseline

    def race(repo):
        with session.write() as tx:
            session.event(tx, "change")
        return original(repo)

    monkeypatch.setattr(Repository, "inventory_baseline", race)
    with pytest.raises(ConflictError):
        warm_cache.warm(session)
    assert warm_cache.read(session, "issues") is None


def test_small_pages_skip_large_cached_objects(session, monkeypatch):
    from bioflow.services import index
    from tests.conftest import make_node, make_run

    node = make_node(session, "1.数据质控", "Sample")
    for _ in range(3):
        make_run(session, node)

    args = dict(detail="auto", top_k=1)
    first = context.get_context(session, **args)
    next_page = context.get_context(session, cursor=first["next_cursor"], **args)
    assert not discovery.changes(session)["changes"], discovery.changes(session)
    before = overview.dashboard(session, summary=True)
    impact = overview.impact_page(session)
    warm_cache.warm(session)
    assert index.stats(session)["warm_cache"]["current"]
    read = warm_cache.read

    def small(s, name):
        assert name not in {"graph", "candidates"}
        return read(s, name)

    monkeypatch.setattr(warm_cache, "read", small)
    assert context.get_context(session, **args) == first
    assert context.get_context(session, cursor=first["next_cursor"], **args) == next_page
    assert overview.dashboard(session, summary=True) == before
    assert overview.impact_page(session) == impact
    with session.write() as tx:
        session.event(tx, "changed")
    assert not index.stats(session)["warm_cache"]["current"]
