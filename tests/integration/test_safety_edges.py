"""Safety refusals that must never be bypassed (FR-16 / FR-17, T08 / T09)."""

from __future__ import annotations

import os

import pytest

from bioflow.core.errors import ConflictError, UsageError
from bioflow.core.models import ArtifactSpec, FinishSpec, RunSpec
from bioflow.runtime import Session
from bioflow.services import artifacts as artifacts_service
from bioflow.services import cleanup as cleanup_service
from bioflow.services import nodes as nodes_service
from tests.conftest import make_node, make_run, write_file


def _reasons_for(session: Session, run_ids: list[str], relpath: str) -> list[str]:
    preview = cleanup_service.collect_archive_candidates(session, run_ids=run_ids)
    for entry in preview["blocked"]:
        if entry["relpath"] == relpath:
            return entry["reasons"]
    for entry in preview["candidates"]:
        if entry["relpath"] == relpath:
            return []
    raise AssertionError(f"{relpath} was not evaluated")


def _attach(
    session: Session,
    run_id: str,
    relpath: str,
    *,
    ownership: str = "owned",
    protected: bool = False,
    kind: str = "output",
) -> str:
    artifact_id = session.repo.insert_artifact(
        {
            "producing_run_id": run_id,
            "relpath": relpath,
            "kind": kind,
            "ownership": ownership,
            "protected": protected,
            "fingerprint": {},
            "storage_status": "present",
            "size_bytes": 1,
        }
    )
    session.repo.add_ref(run_id, artifact_id, "output")
    return artifact_id


@pytest.fixture
def owned_run(session: Session) -> str:
    node = make_node(session, "1.数据质控", "QC")
    return make_run(session, node, outputs=["1.数据质控/4.Result/qc.rds"])


def test_normal_output_is_a_candidate(session: Session, owned_run: str) -> None:
    assert _reasons_for(session, [owned_run], "1.数据质控/4.Result/qc.rds") == []


def test_protected_and_foreign_ownership_are_blocked(session: Session, owned_run: str) -> None:
    write_file(session.root, "1.数据质控/4.Result/p.rds")
    write_file(session.root, "1.数据质控/4.Result/s.rds")
    _attach(session, owned_run, "1.数据质控/4.Result/p.rds", protected=True)
    _attach(session, owned_run, "1.数据质控/4.Result/s.rds", ownership="shared")
    assert any("受保护" in r for r in _reasons_for(session, [owned_run], "1.数据质控/4.Result/p.rds"))
    assert any("owned" in r for r in _reasons_for(session, [owned_run], "1.数据质控/4.Result/s.rds"))


def test_formal_documents_and_metadata_are_blocked(session: Session, owned_run: str) -> None:
    write_file(session.root, "Project_Progress.txt", "# 进度模块速览\n")
    write_file(session.root, ".bioflow/plans/keep.json", "{}")
    _attach(session, owned_run, "Project_Progress.txt")
    _attach(session, owned_run, ".bioflow/plans/keep.json")
    assert any("正式文档" in r for r in _reasons_for(session, [owned_run], "Project_Progress.txt"))
    assert any("元数据" in r for r in _reasons_for(session, [owned_run], ".bioflow/plans/keep.json"))


def test_directory_hardlink_and_duplicate_versions_are_blocked(
    session: Session, owned_run: str
) -> None:
    (session.root / "1.数据质控/4.Result/dir").mkdir()
    _attach(session, owned_run, "1.数据质控/4.Result/dir")
    assert any("普通文件" in r for r in _reasons_for(session, [owned_run], "1.数据质控/4.Result/dir"))

    original = session.root / "1.数据质控/4.Result/hl.rds"
    original.write_text("x", encoding="utf-8")
    link = session.root / "1.数据质控/4.Result/hl_link.rds"
    try:
        os.link(original, link)
    except OSError:  # pragma: no cover - filesystems without hardlinks
        pytest.skip("hardlink not available")
    _attach(session, owned_run, "1.数据质控/4.Result/hl_link.rds")
    reasons = _reasons_for(session, [owned_run], "1.数据质控/4.Result/hl_link.rds")
    assert any("硬链接" in r for r in reasons)

    # a second "present" version of the same path makes ownership ambiguous
    session.repo.insert_artifact(
        {
            "producing_run_id": owned_run,
            "relpath": "1.数据质控/4.Result/hl_link.rds",
            "kind": "output",
            "ownership": "owned",
            "protected": False,
            "fingerprint": {},
            "storage_status": "present",
            "size_bytes": 1,
        }
    )
    reasons = _reasons_for(session, [owned_run], "1.数据质控/4.Result/hl_link.rds")
    assert any("多个 present" in r for r in reasons)


def test_unfinished_and_outside_runs_block_archiving(session: Session, owned_run: str) -> None:
    node = make_node(session, "1.数据质控", "Later")
    unfinished = nodes_service.register_run(session, node, RunSpec(method="x"))["run"]["id"]
    artifact_id = next(
        a["id"]
        for a in session.repo.refs_of_run(owned_run)
        if a["relpath"] == "1.数据质控/4.Result/qc.rds"
    )
    session.repo.add_ref(unfinished, artifact_id, "input")

    outside = _reasons_for(session, [owned_run], "1.数据质控/4.Result/qc.rds")
    assert any("保留运行" in r or "不在剪枝范围" in r for r in outside)
    inside = _reasons_for(session, [owned_run, unfinished], "1.数据质控/4.Result/qc.rds")
    assert any("尚未结束" in r for r in inside)


def test_fingerprint_drift_blocks_archiving(session: Session, owned_run: str) -> None:
    (session.root / "1.数据质控/4.Result/qc.rds").write_text("rewritten", encoding="utf-8")
    reasons = _reasons_for(session, [owned_run], "1.数据质控/4.Result/qc.rds")
    assert any("指纹" in r for r in reasons)


def test_node_name_conflict_and_dry_run(session: Session) -> None:
    module_id = session.repo.module_by_relpath("1.数据质控")["id"]
    nodes_service.create_node(session, module_id=module_id, logical_name="QC", method_type="Seurat")
    with pytest.raises(ConflictError):
        nodes_service.create_node(
            session, module_id=module_id, logical_name="QC", method_type="Scanpy"
        )
    dry = nodes_service.create_node(
        session, module_id=module_id, logical_name="New", method_type="X", dry_run=True
    )
    assert dry["dry_run"] is True and dry["would_create"]["logical_name"] == "New"
    with pytest.raises(UsageError):
        nodes_service.create_node(session, module_id=module_id, logical_name="   ")


def test_input_by_artifact_id(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    run = make_run(session, node, outputs=["1.数据质控/4.Result/qc.rds"])
    artifact_id = next(a["id"] for a in session.repo.refs_of_run(run) if a["ref_role"] == "output")

    write_file(session.root, "1.数据质控/4.Result/ref.csv")
    external = artifacts_service.register_artifact(
        session, ArtifactSpec(relpath="1.数据质控/4.Result/ref.csv", kind="evidence")
    )
    downstream = make_node(session, "2.细胞聚类", "ByArtifact")
    result = nodes_service.register_run(
        session,
        downstream,
        RunSpec(
            method="x",
            inputs=[{"artifact_id": artifact_id}, {"artifact_id": external["id"]}],
        ),
    )
    assert session.repo.dependencies_of(result["run"]["id"])[0]["parent_run_id"] == run
    assert any("没有登记的生成运行" in n for n in result["notes"])

    (session.root / "1.数据质控/4.Result/ref.csv").unlink()
    drifted = nodes_service.register_run(
        session, downstream, RunSpec(method="y", inputs=[{"artifact_id": external["id"]}])
    )
    assert drifted["run"]["input_complete"] is False
    assert any("输入文件缺失" in w for w in drifted["warnings"])


def test_finish_missing_output_is_not_valid(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    run = nodes_service.register_run(session, node, RunSpec(method="x"))["run"]["id"]
    result = nodes_service.finish_run(
        session,
        run,
        FinishSpec(execution_status="succeeded", outputs=[{"relpath": "1.数据质控/4.Result/none.rds"}]),
    )
    assert result["run"]["validity"] == "unknown"
    assert any("输出文件缺失" in r for r in result["validity_reasons"])
    assert any("输出文件缺失" in w for w in result["warnings"])
