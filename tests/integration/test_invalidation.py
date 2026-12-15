from __future__ import annotations

import hashlib

import pytest

from bioflow.core.errors import ConflictError, UsageError
from bioflow.runtime import Session
from bioflow.services import branches as branches_service
from bioflow.services import nodes as nodes_service
from bioflow.services import plans as plans_service
from tests.conftest import make_run, write_file


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_cascade_invalidation_only_affects_descendants(
    session: Session, qc_chain: dict[str, str]
) -> None:
    progress = write_file(
        session.root,
        "Project_Progress.txt",
        "# 进度模块速览\n\n- 1.数据质控：已完成\n\n# 模块分析记录\n\n## 1.数据质控\n\n- 2026-01-01：QC 完成\n",
    )
    progress_hash = _sha(progress)
    raw = session.root / "Database/RawData/raw_counts.mtx"
    raw_hash = _sha(raw)

    # independent branch derived from a second QC run
    qc2 = make_run(
        session,
        qc_chain["node_qc"],
        params={"min_cells": 5},
        outputs=["1.数据质控/4.Result/qc_v2.rds"],
    )
    independent = make_run(
        session,
        qc_chain["node_cluster"],
        inputs=[qc2],
        outputs=["2.细胞聚类/4.Result/cluster_v2.rds"],
    )

    preview = nodes_service.preview_invalidation(session, qc_chain["qc"], "QC 方法不正确")
    assert len(preview["affected_runs"]) == 5
    assert qc2 not in {r["id"] for r in preview["affected_runs"]}
    assert preview["affected_artifacts"]

    result = nodes_service.invalidate_run(session, qc_chain["qc"], "QC 方法不正确")
    plan = result["plan"]
    plans_service.apply_plan(session, plan["id"], digest=plan["digest"])

    for key in ("qc", "harmony", "cluster", "annotation", "deg"):
        run = session.repo.run(qc_chain[key])
        assert run["validity"] == "invalidated", key
    assert "QC 方法不正确" in session.repo.run(qc_chain["qc"])["invalidation_reason"]
    assert "上游运行" in session.repo.run(qc_chain["cluster"])["invalidation_reason"]

    # untouched: independent branch, raw data, formal progress document
    assert session.repo.run(qc2)["validity"] == "valid"
    assert session.repo.run(independent)["validity"] == "valid"
    assert _sha(raw) == raw_hash
    assert _sha(progress) == progress_hash


def test_invalidation_requires_reason_and_plan(session: Session, qc_chain: dict[str, str]) -> None:
    with pytest.raises(UsageError):
        nodes_service.preview_invalidation(session, qc_chain["qc"], "  ")
    with pytest.raises(UsageError):
        nodes_service.preview_invalidation(session, qc_chain["qc"], "")


def test_double_invalidation_rejected(session: Session, qc_chain: dict[str, str]) -> None:
    result = nodes_service.invalidate_run(session, qc_chain["qc"], "方法错误")
    plans_service.apply_plan(session, result["plan"]["id"], digest=result["plan"]["digest"])
    with pytest.raises(ConflictError):
        nodes_service.preview_invalidation(session, qc_chain["qc"], "再次失效")


def test_branch_becomes_unusable_after_invalidation(
    session: Session, live_chain: dict[str, str]
) -> None:
    branch = branches_service.create_branch(
        session, name="harmony", tips=[live_chain["cluster"]]
    )["branch"]
    assert branches_service.branch_detail(session, branch["name"])["usable"] is True
    result = nodes_service.invalidate_run(session, live_chain["harmony"], "批次校正错误")
    plans_service.apply_plan(session, result["plan"]["id"], digest=result["plan"]["digest"])
    detail = branches_service.branch_detail(session, branch["name"])
    assert detail["usable"] is False
    assert detail["accept_blockers"]


def test_rejected_plan_after_state_change(session: Session, qc_chain: dict[str, str]) -> None:
    preview = nodes_service.preview_invalidation(session, qc_chain["cluster"], "错误")
    plan = plans_service.prepare_plan(
        session, kind="invalidate", request={"run_id": qc_chain["cluster"]}, plan=preview
    )
    # any later write invalidates the frozen plan
    make_run(
        session,
        qc_chain["node_harmony"],
        outputs=["2.细胞聚类/4.Result/harmony_v2.rds"],
    )
    with pytest.raises(ConflictError):
        plans_service.apply_plan(session, plan["id"], digest=plan["digest"])


def test_wrong_digest_refused(session: Session, qc_chain: dict[str, str]) -> None:
    from bioflow.core.errors import SafetyError

    preview = nodes_service.preview_invalidation(session, qc_chain["deg"], "错误")
    plan = plans_service.prepare_plan(
        session, kind="invalidate", request={"run_id": qc_chain["deg"]}, plan=preview
    )
    with pytest.raises(SafetyError):
        plans_service.apply_plan(session, plan["id"], digest="0" * 64)
