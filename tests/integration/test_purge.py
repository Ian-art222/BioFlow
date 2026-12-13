"""FR-18: permanent reclamation is tombstoned, plan-gated and CLI-only."""

from __future__ import annotations

import os

import pytest

from bioflow.core.errors import ConflictError, SafetyError
from bioflow.runtime import Session
from bioflow.services import branches as branches_service
from bioflow.services import cleanup as cleanup_service
from bioflow.services import plans as plans_service
from tests.conftest import make_node, make_run


def _archived_cca(session: Session, *, prune: bool = True) -> dict[str, str]:
    node_qc = make_node(session, "1.数据质控", "QC")
    qc = make_run(
        session,
        node_qc,
        outputs=["1.数据质控/4.Result/qc.rds"],
        script="1.数据质控/1.Script/01.Script-QC.R",
    )
    node_h = make_node(session, "2.细胞聚类", "Harmony")
    harmony = make_run(session, node_h, inputs=[qc], outputs=["2.细胞聚类/4.Result/h.rds"])
    node_c = make_node(session, "2.细胞聚类", "CCA")
    cca = make_run(session, node_c, inputs=[qc], outputs=["2.细胞聚类/4.Result/cca.rds"])
    branches_service.create_branch(session, name="cca", tips=[cca])
    branches_service.create_branch(session, name="harmony", tips=[harmony])
    if prune:
        prepared = branches_service.prepare_prune(session, ["cca"])
        plans_service.apply_plan(
            session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
        )
    archived = cleanup_service.prepare_archive(session, branch_names=["cca"])
    plans_service.apply_plan(
        session, archived["plan"]["id"], digest=archived["plan"]["digest"]
    )
    item = next(i for i in archived["items"] if i["relpath"] == "2.细胞聚类/4.Result/cca.rds")
    return {
        "qc": qc,
        "harmony": harmony,
        "cca": cca,
        "artifact": item["artifact_id"],
        "archive_relpath": item["archive_relpath"],
    }


def test_purge_requires_policy_flag(session: Session) -> None:
    data = _archived_cca(session)
    with pytest.raises(SafetyError, match="未开启"):
        cleanup_service.prepare_purge(session, [data["artifact"]])


def test_purge_rejects_artifact_referenced_by_current_run(session: Session) -> None:
    session.bundle.base.cleanup.permanent_delete_enabled = True
    data = _archived_cca(session, prune=False)
    preview = cleanup_service.collect_purge_candidates(session, [data["artifact"]])
    assert preview["items"] == []
    assert preview["blocked"]
    assert any("拒绝回收" in r for r in preview["blocked"][0]["reasons"])
    with pytest.raises(SafetyError, match="不满足永久回收条件"):
        cleanup_service.prepare_purge(session, [data["artifact"]])


def test_purge_deletes_file_keeps_tombstone(session: Session) -> None:
    session.bundle.base.cleanup.permanent_delete_enabled = True
    data = _archived_cca(session)
    archive_path = session.root / data["archive_relpath"]
    assert archive_path.exists()

    prepared = cleanup_service.prepare_purge(session, [data["artifact"]])
    assert prepared["plan"]["kind"] == "purge"
    result = plans_service.apply_plan(
        session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
    )

    assert result["status"] == "applied"
    assert result["purged"]
    assert not archive_path.exists()
    artifact = session.repo.artifact(data["artifact"])
    assert artifact["storage_status"] == "purged"
    assert artifact["relpath"] == "2.细胞聚类/4.Result/cca.rds"
    assert artifact["fingerprint"]
    events = session.repo.events(target_id=data["artifact"])
    tombstone = next(e for e in events if e["action"] == "artifact_purged")
    assert tombstone["payload"]["tombstone"]["artifact_id"] == data["artifact"]
    assert tombstone["payload"]["tombstone"]["fingerprint"]["sha256"]


def test_purge_refuses_file_changed_after_prepare(session: Session) -> None:
    session.bundle.base.cleanup.permanent_delete_enabled = True
    data = _archived_cca(session)
    prepared = cleanup_service.prepare_purge(session, [data["artifact"]])
    archive_path = session.root / data["archive_relpath"]
    archive_path.write_text("tampered", encoding="utf-8")

    result = plans_service.apply_plan(
        session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
    )
    assert result["status"] == "failed"
    assert archive_path.exists()
    assert session.repo.artifact(data["artifact"])["storage_status"] == "archived"


def test_purge_plan_expires_after_any_write(session: Session) -> None:
    session.bundle.base.cleanup.permanent_delete_enabled = True
    data = _archived_cca(session)
    prepared = cleanup_service.prepare_purge(session, [data["artifact"]])
    make_node(session, "2.细胞聚类", "Later")
    with pytest.raises(ConflictError):
        plans_service.apply_plan(
            session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
        )


def test_purge_never_deletes_present_file(session: Session) -> None:
    session.bundle.base.cleanup.permanent_delete_enabled = True
    node = make_node(session, "1.数据质控", "QC")
    run = make_run(session, node, outputs=["1.数据质控/4.Result/keep.rds"])
    artifact = next(
        a for a in session.repo.artifacts() if a["relpath"] == "1.数据质控/4.Result/keep.rds"
    )
    preview = cleanup_service.collect_purge_candidates(session, [artifact["id"]])
    assert preview["items"] == []
    assert preview["blocked"]
    assert (session.root / "1.数据质控/4.Result/keep.rds").exists()
    assert run


def test_purge_refuses_hardlinked_archive(session: Session) -> None:
    session.bundle.base.cleanup.permanent_delete_enabled = True
    data = _archived_cca(session)
    archive_path = session.root / data["archive_relpath"]
    os.link(archive_path, archive_path.with_suffix(".link"))
    preview = cleanup_service.collect_purge_candidates(session, [data["artifact"]])
    assert preview["items"] == []
    assert any("硬链接" in reason for reason in preview["blocked"][0]["reasons"])


def test_purge_refuses_archive_path_outside_trash(session: Session) -> None:
    session.bundle.base.cleanup.permanent_delete_enabled = True
    data = _archived_cca(session)
    with session.write() as tx:
        tx.conn.execute(
            "UPDATE file_operations SET archive_relpath = 'outside/file.rds'"
            " WHERE artifact_id = ?",
            (data["artifact"],),
        )
    preview = cleanup_service.collect_purge_candidates(session, [data["artifact"]])
    assert preview["items"] == []
    assert any("trash" in reason for reason in preview["blocked"][0]["reasons"])
