"""FR-22: recover repairs only provably consistent states, never files."""

from __future__ import annotations

from bioflow.runtime import Session
from bioflow.services import branches as branches_service
from bioflow.services import cleanup as cleanup_service
from bioflow.services import plans as plans_service
from bioflow.services import recovery as recovery_service
from tests.conftest import make_node, make_run


def _archived(session: Session) -> tuple[str, dict]:
    node_qc = make_node(session, "1.数据质控", "QC")
    qc = make_run(session, node_qc, outputs=["1.数据质控/4.Result/qc.rds"])
    node_a = make_node(session, "2.细胞聚类", "A")
    a = make_run(session, node_a, inputs=[qc], outputs=["2.细胞聚类/4.Result/a.rds"])
    branches_service.create_branch(session, name="a", tips=[a])
    branches_service.create_branch(session, name="keep", tips=[qc])
    prepared = cleanup_service.prepare_archive(session, branch_names=["a"])
    plans_service.apply_plan(
        session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
    )
    item = next(i for i in prepared["items"] if i["relpath"] == "2.细胞聚类/4.Result/a.rds")
    return prepared["plan"]["id"], item


def test_complete_interrupted_registration(session: Session) -> None:
    plan_id, item = _archived(session)
    # simulate a crash after os.replace but before the per-file DB update
    with session.write() as tx:
        tx.conn.execute(
            "UPDATE artifacts SET storage_status = 'present' WHERE id = ?",
            (item["artifact_id"],),
        )
        tx.conn.execute(
            "UPDATE file_operations SET phase = 'pending' WHERE artifact_id = ?",
            (item["artifact_id"],),
        )
        tx.conn.execute(
            "UPDATE operation_plans SET status = 'applying' WHERE id = ?", (plan_id,)
        )

    preview = recovery_service.scan(session)
    entry = next(
        i for i in preview["items"]
        if i["kind"] == "file_operation" and i["artifact_id"] == item["artifact_id"]
    )
    assert entry["action"] == "complete_registration"
    assert entry["safe_to_apply"] is True

    result = recovery_service.apply(session)
    assert result["applied"]
    artifact = session.repo.artifact(item["artifact_id"])
    assert artifact["storage_status"] == "archived"
    assert session.repo.plan(plan_id)["status"] == "applied"
    assert (session.root / item["archive_relpath"]).exists()


def test_mark_missing_artifact(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    run = make_run(session, node, outputs=["1.数据质控/4.Result/gone.rds"])
    artifact = next(
        a for a in session.repo.artifacts() if a["relpath"] == "1.数据质控/4.Result/gone.rds"
    )
    (session.root / artifact["relpath"]).unlink()

    preview = recovery_service.scan(session)
    entry = next(i for i in preview["items"] if i["artifact_id"] == artifact["id"])
    assert entry["action"] == "mark_missing"
    recovery_service.apply(session)
    assert session.repo.artifact(artifact["id"])["storage_status"] == "missing"
    assert run
    events = session.repo.events(target_id=artifact["id"])
    assert any(e["action"] == "recovery_marked_missing" for e in events)


def test_fingerprint_drift_is_never_auto_refreshed(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    make_run(session, node, outputs=["1.数据质控/4.Result/drift.rds"])
    artifact = next(
        a for a in session.repo.artifacts() if a["relpath"] == "1.数据质控/4.Result/drift.rds"
    )
    path = session.root / artifact["relpath"]
    original = artifact["fingerprint"]
    path.write_text("externally-overwritten", encoding="utf-8")

    preview = recovery_service.scan(session)
    entry = next(i for i in preview["items"] if i["artifact_id"] == artifact["id"])
    assert entry["action"] == "manual_review"
    assert entry["safe_to_apply"] is False

    result = recovery_service.apply(session)
    assert all(i["artifact_id"] != artifact["id"] for i in result["applied"])
    current = session.repo.artifact(artifact["id"])
    assert current["fingerprint"] == original
    assert current["storage_status"] == "present"


def test_ambiguous_file_states_are_not_applied(session: Session) -> None:
    plan_id, item = _archived(session)
    with session.write() as tx:
        tx.conn.execute(
            "UPDATE operation_plans SET status = 'applying' WHERE id = ?", (plan_id,)
        )
    archive_path = session.root / item["archive_relpath"]
    original = session.root / item["relpath"]
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_text("recreated", encoding="utf-8")
    # both source and archive exist -> manual conflict
    entry = next(
        i for i in recovery_service.scan(session)["items"]
        if i["kind"] == "file_operation" and i["artifact_id"] == item["artifact_id"]
    )
    assert entry["action"] == "manual_conflict"
    assert entry["safe_to_apply"] is False

    # source exists, archive gone -> retry, still not auto-applied
    archive_path.unlink()
    entry = next(
        i for i in recovery_service.scan(session)["items"]
        if i["kind"] == "file_operation" and i["artifact_id"] == item["artifact_id"]
    )
    assert entry["action"] == "retry_move"
    assert entry["safe_to_apply"] is False

    # neither exists -> manual missing
    original.unlink()
    entry = next(
        i for i in recovery_service.scan(session)["items"]
        if i["kind"] == "file_operation" and i["artifact_id"] == item["artifact_id"]
    )
    assert entry["action"] == "manual_missing"
    assert session.repo.artifact(item["artifact_id"])["storage_status"] == "archived"
    assert plan_id
