"""Status and graph summaries should not require loading full run records."""

import pytest

from bioflow.core.errors import NotFoundError, UsageError
from bioflow.services import branches, nodes, plans, project
from bioflow.storage import repositories
from tests.conftest import make_node, make_run


def test_status_counts_versions_empty_nodes_and_multiple_tips(session, live_chain, monkeypatch):
    repo = session.repo
    first, second = repo.modules()
    make_node(session, first["relpath"], "empty")
    failed = make_run(session, live_chain["node_qc"], status="failed")
    branches.create_branch(session, name="mixed", tips=[live_chain["qc"], failed])
    branches.create_branch(session, name="valid", tips=[live_chain["qc"], live_chain["deg"]])
    plan = plans.prepare_plan(
        session,
        kind="invalidate",
        request={"run_id": live_chain["deg"]},
        plan=nodes.preview_invalidation(session, live_chain["deg"], "synthetic"),
    )
    revision = session.revision
    artifacts = repo.artifacts()
    assert [b["usable"] for b in project.project_status(session)["branches"]] == [False, True]
    output = next(a for a in artifacts if a["producing_run_id"] == live_chain["qc"])
    with session.write() as tx:
        repo.update_artifact(output["id"], storage_status="missing")
        session.event(tx, "synthetic_missing_artifact")
    expected = project.project_status(session)
    assert expected["modules"] == [
        {**first, "nodes": 2, "runs": 2, "valid_runs": 1, "invalidated_runs": 0},
        {**second, "nodes": 4, "runs": 4, "valid_runs": 4, "invalidated_runs": 0},
    ]
    assert [b["usable"] for b in expected["branches"]] == [False, False]
    assert all(b["tips"] == repo.tips(b["id"]) for b in expected["branches"])
    warnings = {w["code"]: w for w in expected["warnings"]}
    assert warnings["pending_plans"]["plan_ids"] == [plan["id"]]
    assert "missing_artifacts" in warnings and "unverified_runs_present" in warnings
    assert expected["counts"]["artifacts_by_storage"]["missing"] == 1
    assert expected["counts"]["artifacts"] == len(artifacts)
    assert expected["counts"]["unverified_runs"] == 1
    scoped = project.project_status(session, module_id=second["id"])
    assert scoped["modules"] == [expected["modules"][1]]
    assert scoped["counts"] == {**expected["counts"], "modules": 1}

    def no_payload(*args):
        raise AssertionError("status should not load full run records")

    monkeypatch.setattr(repositories.Repository, "runs", no_payload)
    monkeypatch.setattr(repositories.Repository, "run", no_payload)
    assert project.project_status(session) == expected
    assert session.revision == revision + 1


def test_local_graph_preserves_induced_edges(session, qc_chain, monkeypatch):
    root = qc_chain["cluster"]
    parent = qc_chain["harmony"]
    child = qc_chain["deg"]
    with session.write() as tx:
        session.repo.add_dependency(parent, child)
        session.repo.add_dependency(parent, root, role="secondary")
        session.event(tx, "synthetic_dependencies_added")

    def no_full_graph(*args):
        raise AssertionError("local queries should not fetch the entire graph")

    monkeypatch.setattr(repositories.Repository, "dependency_edges", no_full_graph)
    local = nodes.graph_view(session, run_id=root)
    assert {n["run_id"] for n in local["nodes"]} == {parent, root, child, qc_chain["annotation"]}
    assert len(local["edges"]) == 4
    assert local["roots"] == [parent]
    assert set(local["shared_runs"]) == {parent, root}
    assert [n["run_id"] for n in local["nodes"] if n["multi_parent"]] == [child]
    upstream = nodes.graph_view(session, run_id=child, depth=1)
    assert len(upstream["edges"]) == 3
    assert upstream["roots"] == [parent]
    assert nodes.graph_view(session, run_id=child, depth=0)["roots"] == [child]


def test_graph_prefix_only_loads_matching_run(session, monkeypatch):
    node = make_node(session, "1.数据质控", "synthetic")
    with session.write() as tx:
        for rid in ("run_01", "run_02", "runX01", "RUN_01"):
            session.repo.insert_run(
                {
                    "id": rid,
                    "node_id": node,
                    "version": session.repo.max_version(node) + 1,
                    "execution_status": "succeeded",
                }
            )
        session.event(tx, "synthetic_runs_created")

    def no_full_runs(*args):
        raise AssertionError("prefix lookup should not read every run payload")

    monkeypatch.setattr(repositories.Repository, "runs", no_full_runs)
    assert nodes.graph_view(session, run_id="RUN_")["roots"] == ["RUN_01"]
    with pytest.raises(UsageError) as exc:
        nodes.graph_view(session, run_id="run_")
    assert set(exc.value.details["matches"]) == {"run_01", "run_02"}
    with pytest.raises(NotFoundError):
        nodes.graph_view(session, run_id="run%")


def test_status_after_invalidation(session, qc_chain):
    target = qc_chain["cluster"]
    plan = plans.prepare_plan(
        session,
        kind="invalidate",
        request={"run_id": target},
        plan=nodes.preview_invalidation(session, target, "synthetic"),
    )
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    status = project.project_status(session)
    assert status["counts"]["invalidated_runs"] == 3
    assert [m["invalidated_runs"] for m in status["modules"]] == [0, 3]
    warnings = {w["code"]: w for w in status["warnings"]}
    assert "pending_plans" not in warnings
    assert warnings["formal_documents_may_be_stale"]["since_revision"] == session.revision


def test_no_branch_status_does_not_decode_payloads(session, qc_chain, monkeypatch):
    expected = project.project_status(session)

    def no_payload(*args):
        raise AssertionError("no branch eligibility to evaluate")

    monkeypatch.setattr(repositories, "loads", no_payload)
    assert project.project_status(session) == expected
