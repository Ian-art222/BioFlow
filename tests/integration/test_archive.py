from __future__ import annotations

import pytest

from bioflow.core.errors import ConflictError
from bioflow.core.models import FinishSpec, RunSpec
from bioflow.runtime import Session
from bioflow.services import artifacts as artifacts_service
from bioflow.services import branches as branches_service
from bioflow.services import cleanup as cleanup_service
from bioflow.services import nodes as nodes_service
from bioflow.services import plans as plans_service
from tests.conftest import make_node, make_run, write_file


@pytest.fixture
def abandonded_branch(session: Session) -> dict[str, str]:
    node_qc = make_node(session, "1.数据质控", "QC")
    qc = make_run(
        session,
        node_qc,
        outputs=["1.数据质控/4.Result/qc.rds"],
        script="1.数据质控/1.Script/01.Script-QC.R",
    )
    node_a = make_node(session, "2.细胞聚类", "Harmony")
    harmony = make_run(session, node_a, inputs=[qc], outputs=["2.细胞聚类/4.Result/h.rds"])
    node_b = make_node(session, "2.细胞聚类", "CCA")
    cca = make_run(session, node_b, inputs=[qc], outputs=["2.细胞聚类/4.Result/cca.tsv"])
    return {"qc": qc, "harmony": harmony, "cca": cca}


def test_shared_upstream_blocks_archive(session: Session, abandonded_branch: dict) -> None:
    preview = cleanup_service.collect_archive_candidates(
        session, run_ids=[abandonded_branch["cca"]]
    )
    # qc.rds is referenced by the kept harmony run
    blocked_paths = {b["relpath"] for b in preview["blocked"]}
    assert "1.数据质控/4.Result/qc.rds" in blocked_paths


def test_script_never_archived(session: Session, abandonded_branch: dict) -> None:
    preview = cleanup_service.collect_archive_candidates(
        session, run_ids=[abandonded_branch["qc"]]
    )
    blocked = {b["relpath"]: b["reasons"] for b in preview["blocked"]}
    script_reasons = blocked.get("1.数据质控/1.Script/01.Script-QC.R", [])
    assert any("共享脚本" in r for r in script_reasons)


def test_archive_and_restore_roundtrip(session: Session, abandonded_branch: dict) -> None:
    # make the branch exclusive so its output is archivable
    branches_service.create_branch(session, name="cca", tips=[abandonded_branch["cca"]])
    source = session.root / "2.细胞聚类/4.Result/cca.tsv"
    assert source.exists()

    prepared = cleanup_service.prepare_archive(session, branch_names=["cca"])
    plan = prepared["plan"]
    result = plans_service.apply_plan(session, plan["id"], digest=plan["digest"])
    assert result["status"] == "applied"
    assert not source.exists()
    item = next(i for i in prepared["items"] if i["relpath"] == "2.细胞聚类/4.Result/cca.tsv")
    artifact_id = item["artifact_id"]
    archived = session.repo.artifact(artifact_id)
    assert archived["storage_status"] == "archived"
    assert (session.root / item["archive_relpath"]).exists()

    restore = cleanup_service.prepare_restore(session, [artifact_id])
    plans_service.apply_plan(session, restore["plan"]["id"], digest=restore["plan"]["digest"])
    assert source.exists()
    assert session.repo.artifact(artifact_id)["storage_status"] == "present"


def test_prepare_archive_then_state_change(session: Session, abandonded_branch: dict) -> None:
    branches_service.create_branch(session, name="cca", tips=[abandonded_branch["cca"]])
    prepared = cleanup_service.prepare_archive(session, branch_names=["cca"])
    # any write invalidates the frozen plan
    make_node(session, "2.细胞聚类", "Later")
    with pytest.raises(ConflictError):
        plans_service.apply_plan(
            session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
        )


def test_file_changed_after_prepare_is_refused(session: Session, abandonded_branch: dict) -> None:
    branches_service.create_branch(session, name="cca", tips=[abandonded_branch["cca"]])
    prepared = cleanup_service.prepare_archive(session, branch_names=["cca"])
    item = next(i for i in prepared["items"] if i["relpath"] == "2.细胞聚类/4.Result/cca.tsv")
    target = session.root / item["relpath"]
    target.write_text("tampered-content-longer", encoding="utf-8")
    plan = prepared["plan"]
    result = plans_service.apply_plan(session, plan["id"], digest=plan["digest"])
    assert result["status"] == "failed"
    assert result["failed"]
    assert target.exists()
    assert session.repo.artifact(item["artifact_id"])["storage_status"] == "present"


def test_restore_refuses_existing_target(session: Session, abandonded_branch: dict) -> None:
    branches_service.create_branch(session, name="cca", tips=[abandonded_branch["cca"]])
    prepared = cleanup_service.prepare_archive(session, branch_names=["cca"])
    plans_service.apply_plan(
        session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
    )
    item = next(i for i in prepared["items"] if i["relpath"] == "2.细胞聚类/4.Result/cca.tsv")
    artifact_id = item["artifact_id"]
    relpath = item["relpath"]
    write_file(session.root, relpath, "user-recreated")
    restore = cleanup_service.prepare_restore(session, [artifact_id])
    assert restore["conflicts"]
    with pytest.raises(ConflictError):
        plans_service.apply_plan(
            session, restore["plan"]["id"], digest=restore["plan"]["digest"]
        )


def test_restore_refuses_tampered_archive(session: Session, abandonded_branch: dict) -> None:
    branches_service.create_branch(session, name="cca", tips=[abandonded_branch["cca"]])
    prepared = cleanup_service.prepare_archive(session, branch_names=["cca"])
    plans_service.apply_plan(
        session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
    )
    item = next(i for i in prepared["items"] if i["relpath"] == "2.细胞聚类/4.Result/cca.tsv")
    archive_path = session.root / item["archive_relpath"]
    archive_path.write_text("tampered-in-trash", encoding="utf-8")

    restore = cleanup_service.prepare_restore(session, [item["artifact_id"]])
    result = plans_service.apply_plan(
        session, restore["plan"]["id"], digest=restore["plan"]["digest"]
    )
    assert result["status"] == "failed"
    assert not (session.root / item["relpath"]).exists()
    assert session.repo.artifact(item["artifact_id"])["storage_status"] == "archived"
    assert archive_path.exists()


def test_archive_requires_explicit_scope(session: Session) -> None:
    from bioflow.core.errors import UsageError

    with pytest.raises(UsageError):
        cleanup_service.collect_archive_candidates(session)


def test_protected_input_not_candidate(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    run = nodes_service.register_run(
        session,
        node,
        RunSpec(
            method="x", inputs=[{"relpath": "Database/RawData/raw_counts.mtx"}]
        ),
    )["run"]["id"]
    nodes_service.finish_run(session, run, FinishSpec(execution_status="succeeded", outputs=[]))
    preview = cleanup_service.collect_archive_candidates(session, run_ids=[run])
    assert preview["candidates"] == []
    blocked = {b["relpath"] for b in preview["blocked"]}
    assert "Database/RawData/raw_counts.mtx" in blocked


def test_gc_reports_archived_objects(session: Session) -> None:
    data = cleanup_service.gc_candidates(session)
    assert data["blocked"] is False
    assert data["permanent_delete_enabled"] is False
    assert data["archived_artifacts"] == []


def test_artifact_listing_reports_drift(session: Session, abandonded_branch: dict) -> None:
    target = session.root / "2.细胞聚类/4.Result/cca.tsv"
    target.write_text("changed-and-longer", encoding="utf-8")
    entries = artifacts_service.artifact_entries(session, run_id=abandonded_branch["cca"])
    entry = next(e for e in entries if e["relpath"] == "2.细胞聚类/4.Result/cca.tsv")
    assert entry["drift"] == "fingerprint_changed"


def test_move_never_overwrites_racing_destination(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.write_text("original")
    target.write_text("concurrent")
    with pytest.raises(FileExistsError):
        cleanup_service.move_no_replace(source, target)
    assert source.read_text() == "original" and target.read_text() == "concurrent"


def test_archive_rechecks_policy_and_audits_failure(session, abandonded_branch, monkeypatch):
    prepared = cleanup_service.prepare_archive(session, run_ids=[abandonded_branch["cca"]])
    plan = prepared["plan"]
    monkeypatch.setattr(session.bundle, "is_protected", lambda path: True)
    result = plans_service.apply_plan(session, plan["id"], digest=plan["digest"])
    assert result["failed"] and not result["moved"]
    assert any(e["action"] == "archive_failed" for e in session.repo.events())


def test_archive_rejects_modified_plan_payload(session, abandonded_branch):
    from bioflow.core.errors import SafetyError

    plan = cleanup_service.prepare_archive(session, run_ids=[abandonded_branch["cca"]])["plan"]
    with session.write(bump_revision=False) as tx:
        session.repo.update_plan(plan["id"], plan_json='{"items":[]}')
        session.event(tx, "synthetic_corruption")
    with pytest.raises(SafetyError):
        plans_service.apply_plan(session, plan["id"], digest=plan["digest"])
    assert session.repo.plan(plan["id"])["status"] == "prepared"
