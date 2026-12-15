"""Compare local reachability and projections with independent full-graph results."""

import random
from pathlib import Path

import pytest
from scripts.graph_benchmark import _build

from bioflow.core.graph import DependencyGraph
from bioflow.runtime import Session
from bioflow.services import branches, nodes
from bioflow.storage.repositories import Repository


def test_100_seeded_dags(tmp_path: Path):
    _build(tmp_path, 100, 17)
    with Session.open(project=tmp_path) as s:
        for seed in range(100):
            rng = random.Random(seed)
            edges = {
                (f"r{p}", f"r{c}")
                for c in range(1, 100)
                for p in rng.sample(range(c), rng.randrange(min(c, 5) + 1))
            }
            with s.write() as tx:
                tx.conn.execute("DELETE FROM run_dependencies")
                tx.conn.executemany(
                    "INSERT INTO run_dependencies(parent_run_id,child_run_id) VALUES(?,?)",
                    sorted(edges),
                )
                s.event(tx, "synthetic_dag", payload={"seed": seed})
            reference = DependencyGraph(edges)
            sources = {f"r{rng.randrange(10)}" for _ in range(3)}
            tips = {f"r{rng.randrange(80, 100)}" for _ in range(4)}
            ancestors = reference.closure(tips)
            downstream = sources.union(*(reference.descendants(r) for r in sources))
            assert s.repo.reachable(tips, upstream=True) == ancestors, seed
            assert s.repo.reachable(sources, upstream=False) == downstream, seed
            assert s.repo.upstream_edges(tips) == set(reference.subgraph_for(ancestors).edges()), (
                seed
            )
            shared = ancestors & downstream
            assert s.repo.adjacent_edges(shared, upstream=True) & edges == {
                e for e in edges if e[1] in shared
            }, seed


def test_deep_chain_and_plans(tmp_path):
    _build(tmp_path, 1500, 42)
    with Session.open(project=tmp_path) as s:
        chain = {f"r{i}" for i in range(21, 1500)}
        assert s.repo.reachable({"r1499"}, upstream=True) == chain
        assert s.repo.reachable({"r21"}, upstream=False) == chain
        assert s.repo.reachable({"r20"}, upstream=True) == {"r20"}
        assert s.repo.reachable(chain, upstream=False) == chain
        for upstream in (True, False):
            trace = []
            s.db.connection.set_trace_callback(trace.append)
            s.repo.reachable({"r45"}, upstream=upstream)
            s.db.connection.set_trace_callback(None)
            plan = s.db.connection.execute("EXPLAIN QUERY PLAN " + trace[0]).fetchall()
            assert any("SEARCH d USING" in row[3] and "INDEX" in row[3] for row in plan)


def test_local_projections_preserve_sets(session, qc_chain, monkeypatch):
    a, b = qc_chain["annotation"], qc_chain["deg"]
    for name, tips in (("A", [a, b]), ("B", [b])):
        branches.create_branch(session, name=name, tips=tips)

    def collect():
        return (
            nodes.preview_invalidation(session, qc_chain["qc"], "test"),
            branches.branch_detail(session, "A"),
            branches.preview_prune(session, ["A"]),
            branches.compare_branches(session, ["A", "B"]),
        )

    monkeypatch.setenv("BIOFLOW_IMPACT_FAST", "0")
    reference = collect()
    monkeypatch.setenv("BIOFLOW_IMPACT_FAST", "1")
    for method in ("dependency_edges", "refs_of_run", "nodes"):
        monkeypatch.setattr(
            Repository, method, lambda *a, **kw: pytest.fail("global or repeated query")
        )
    assert collect() == reference


def test_revise_uses_local_descendants(session, qc_chain, monkeypatch):
    from bioflow.services import dependency_versions

    monkeypatch.delenv("BIOFLOW_IMPACT_FAST", raising=False)
    monkeypatch.setattr(Repository, "dependency_edges", lambda *_: pytest.fail("full scan"))
    result = dependency_versions.revise(
        session, qc_chain["harmony"], remove=[qc_chain["qc"]], reason="synthetic"
    )
    assert set(result["downstream_ids"]) == {
        qc_chain[key] for key in ("cluster", "annotation", "deg")
    }
