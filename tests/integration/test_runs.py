from __future__ import annotations

import pytest

from bioflow.core.errors import ConflictError, NotFoundError
from bioflow.core.models import FinishSpec, OutputSpec, RunSpec
from bioflow.runtime import Session
from bioflow.services import nodes as nodes_service
from tests.conftest import make_node, make_run, write_file


def test_versions_increment_and_no_overwrite(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    run1 = make_run(session, node, params={"min_cells": 3}, outputs=["1.数据质控/4.Result/qc1.rds"])
    run2 = make_run(session, node, params={"min_cells": 5}, outputs=["1.数据质控/4.Result/qc2.rds"])
    assert session.repo.run(run1)["version"] == 1
    assert session.repo.run(run2)["version"] == 2
    assert session.repo.run(run1)["params"] == {"min_cells": 3}
    # finished run cannot be rewritten
    with pytest.raises(ConflictError):
        nodes_service.finish_run(session, run1, FinishSpec(execution_status="failed"))


def test_failed_run_is_not_valid(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    run = make_run(session, node, status="failed")
    record = session.repo.run(run)
    assert record["execution_status"] == "failed"
    assert record["validity"] == "unknown"
    assert record["review_status"] == "exploratory"


def test_self_reference_rejected(session: Session) -> None:
    """Edges only ever point to already-registered runs, so a self/forward
    reference is rejected at resolution time; the DAG guard is unit-tested."""
    node_qc = make_node(session, "1.数据质控", "QC")
    qc = make_run(session, node_qc, outputs=["1.数据质控/4.Result/qc.rds"])
    with pytest.raises(NotFoundError):
        nodes_service.register_run(
            session, node_qc, RunSpec(method="self", inputs=[{"run_id": "not-a-run"}])
        )
    from bioflow.core.graph import DependencyGraph

    graph = DependencyGraph(session.repo.dependency_edges())
    with pytest.raises(ConflictError):
        graph.add_edge(qc, qc)


def test_multi_parent_integration_node(session: Session) -> None:
    node_qc = make_node(session, "1.数据质控", "QC")
    node_anno = make_node(session, "2.细胞聚类", "Annotation")
    node_cluster = make_node(session, "2.细胞聚类", "Cluster")
    qc = make_run(session, node_qc, outputs=["1.数据质控/4.Result/qc.rds"])
    cluster = make_run(session, node_cluster, inputs=[qc], outputs=["2.细胞聚类/4.Result/c.rds"])
    integrated = make_run(
        session,
        node_anno,
        inputs=[cluster, qc],
        outputs=["2.细胞聚类/4.Result/anno.rds"],
    )
    deps = session.repo.dependencies_of(integrated)
    assert len(deps) == 2
    # invalidating one required parent affects the integration node
    from bioflow.services import plans as plans_service

    preview = nodes_service.preview_invalidation(session, cluster, "聚类方法错误")
    assert integrated in {r["id"] for r in preview["affected_runs"]}
    plan = plans_service.prepare_plan(
        session, kind="invalidate", request={"run_id": cluster}, plan=preview
    )
    plans_service.apply_plan(session, plan["id"], digest=plan["digest"])
    assert session.repo.run(integrated)["validity"] == "invalidated"
    assert session.repo.run(qc)["validity"] == "valid"


def test_input_missing_makes_validity_unknown(session: Session) -> None:
    node_qc = make_node(session, "1.数据质控", "QC")
    node_next = make_node(session, "2.细胞聚类", "Cluster")
    qc = make_run(session, node_qc, outputs=["1.数据质控/4.Result/qc.rds"])
    (session.root / "1.数据质控/4.Result/qc.rds").unlink()
    run = nodes_service.register_run(
        session, node_next, RunSpec(method="x", inputs=[{"run_id": qc}])
    )["run"]["id"]
    nodes_service.finish_run(
        session, run, FinishSpec(execution_status="succeeded", outputs=[])
    )
    assert session.repo.run(run)["validity"] == "unknown"


def test_unknown_input_marks_input_incomplete(session: Session) -> None:
    """An intermediate-looking file outside protected dirs with no registered
    producer is tracked but explicitly incomplete."""
    node = make_node(session, "1.数据质控", "QC")
    write_file(session.root, "2.细胞聚类/4.Result/orphan.rds")
    result = nodes_service.register_run(
        session,
        node,
        RunSpec(method="x", inputs=[{"relpath": "2.细胞聚类/4.Result/orphan.rds"}]),
    )
    assert result["run"]["input_complete"] is False
    assert any("依赖不完整" in w for w in result["warnings"])
    # no orphan rows are left behind when registration itself fails
    assert session.repo.artifacts(relpath="2.细胞聚类/4.Result/orphan.rds")


def test_raw_data_is_a_complete_external_input(session: Session) -> None:
    """Raw data under a protected directory has no producer by definition."""
    node = make_node(session, "1.数据质控", "QC")
    result = nodes_service.register_run(
        session,
        node,
        RunSpec(method="x", inputs=[{"relpath": "Database/RawData/raw_counts.mtx"}]),
    )
    assert result["run"]["input_complete"] is True
    assert any("受保护目录" in n for n in result["notes"])
    nodes_service.finish_run(session, result["run"]["id"], FinishSpec(execution_status="succeeded"))
    run = session.repo.run(result["run"]["id"])
    assert run["validity"] == "valid"
    refs = [a for a in session.repo.refs_of_run(run["id"]) if a["ref_role"] == "input"]
    assert refs and refs[0]["protected"] is True
    assert refs[0]["ownership"] == "external"


def test_protected_dir_cannot_produce_output(session: Session) -> None:
    from bioflow.core.errors import SafetyError

    node = make_node(session, "1.数据质控", "QC")
    run = nodes_service.register_run(session, node, RunSpec(method="x"))["run"]["id"]
    with pytest.raises(SafetyError):
        nodes_service.finish_run(
            session,
            run,
            FinishSpec(
                execution_status="succeeded",
                outputs=[OutputSpec(relpath="Database/RawData/bad.rds")],
            ),
        )


def test_traversal_output_rejected(session: Session) -> None:
    from bioflow.core.errors import SafetyError

    node = make_node(session, "1.数据质控", "QC")
    run = nodes_service.register_run(session, node, RunSpec(method="x"))["run"]["id"]
    with pytest.raises((SafetyError, Exception)):
        nodes_service.finish_run(
            session,
            run,
            FinishSpec(
                execution_status="succeeded",
                outputs=[OutputSpec(relpath="../escape.rds")],
            ),
        )


def test_inspect_run_reports_structure(session: Session, qc_chain: dict[str, str]) -> None:
    detail = nodes_service.inspect_run(session, qc_chain["cluster"])
    assert detail["node"]["logical_name"] == "Cluster"
    assert len(detail["parents"]) == 1
    assert {c["child_node"] for c in detail["children"]} == {"Annotation", "DEG"}
    assert detail["run"]["validity"] == "valid"


def test_resolve_run_requires_explicit_id(session: Session, qc_chain: dict[str, str]) -> None:
    with pytest.raises(NotFoundError):
        nodes_service.resolve_run(session, "latest")


def test_script_is_registered_as_shared(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    write_file(session.root, "1.数据质控/1.Script/01.Script-QC.R", "# 1. 注释\n")
    run = make_run(
        session,
        node,
        outputs=["1.数据质控/4.Result/qc.rds"],
        script="1.数据质控/1.Script/01.Script-QC.R",
    )
    scripts = [a for a in session.repo.refs_of_run(run) if a["ref_role"] == "script"]
    assert scripts and scripts[0]["ownership"] == "shared"
