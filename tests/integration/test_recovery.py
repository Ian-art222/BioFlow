from __future__ import annotations

import os

from bioflow.runtime import Session
from bioflow.services import branches as branches_service
from bioflow.services import cleanup as cleanup_service
from bioflow.services import doctor as doctor_service
from bioflow.storage.repositories import Repository


def _prepare_archive(session: Session, run_id: str) -> dict:
    branches_service.create_branch(session, name="tmp-branch", tips=[run_id])
    return cleanup_service.prepare_archive(session, branch_names=["tmp-branch"])


def test_interrupted_archive_is_diagnosable(session: Session, qc_chain: dict) -> None:
    """Simulate a crash after rename but before the DB update (T11)."""
    prepared = _prepare_archive(session, qc_chain["deg"])
    plan = prepared["plan"]
    item = prepared["items"][0]

    # mark the plan applying and log a pending file operation, then move the file
    with session.write() as tx:
        repo = Repository(tx.conn)
        repo.update_plan(plan["id"], status="applying")
        repo.insert_file_operation(
            {
                "plan_id": plan["id"],
                "artifact_id": item["artifact_id"],
                "old_relpath": item["relpath"],
                "archive_relpath": item["archive_relpath"],
                "expected_fingerprint": item["fingerprint"],
                "phase": "pending",
            }
        )
    source = session.root / item["relpath"]
    dest = session.root / item["archive_relpath"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, dest)

    report = doctor_service.run_doctor(session)
    recovery = report["details"]["plans"]["recovery"]
    assert recovery
    assert recovery[0]["action"] == "complete_registration"
    assert report["ok"] is False  # requires human handling, never auto-fixed


def test_both_present_is_manual_conflict(session: Session, qc_chain: dict) -> None:
    prepared = _prepare_archive(session, qc_chain["deg"])
    plan = prepared["plan"]
    item = prepared["items"][0]
    with session.write() as tx:
        repo = Repository(tx.conn)
        repo.update_plan(plan["id"], status="partial")
        repo.insert_file_operation(
            {
                "plan_id": plan["id"],
                "artifact_id": item["artifact_id"],
                "old_relpath": item["relpath"],
                "archive_relpath": item["archive_relpath"],
                "expected_fingerprint": item["fingerprint"],
                "phase": "failed",
            }
        )
    (session.root / item["archive_relpath"]).parent.mkdir(parents=True, exist_ok=True)
    (session.root / item["archive_relpath"]).write_text("copy", encoding="utf-8")
    report = doctor_service.run_doctor(session)
    actions = {r["action"] for r in report["details"]["plans"]["recovery"]}
    assert "manual_conflict" in actions
