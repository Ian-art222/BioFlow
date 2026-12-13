"""Explicit consistency recovery for interrupted file operations (FR-22).

``doctor`` stays read-only. ``recover`` first scans, then applies only the
provably safe subset:

* a file that was moved into ``.bioflow/trash`` but whose database status was
  not updated (source gone, archive exists, fingerprint matches) is re-registered
  as archived;
* a ``present`` artifact whose file is gone is marked ``missing``.

It never deletes or moves files, never rewrites fingerprints, and never
invalidates scientific results by itself. Drift and ambiguous file states are
reported for a human/``run invalidate`` decision.
"""

from __future__ import annotations

from typing import Any

from ..core.fingerprints import fingerprint_matches
from ..runtime import Session
from ..storage.repositories import Repository


def _classify(session: Session, op: dict[str, Any]) -> dict[str, Any]:
    source = session.root / op["old_relpath"]
    dest = session.root / op["archive_relpath"]
    source_exists = source.exists()
    dest_exists = dest.exists()
    artifact = session.repo.find_artifact(op["artifact_id"]) if op["artifact_id"] else None
    fingerprint_ok = bool(
        artifact
        and artifact["fingerprint"]
        and dest_exists
        and fingerprint_matches(artifact["fingerprint"], dest, strong=True)
    )
    if source_exists and not dest_exists:
        action = "retry_move"
        safe = False
        hint = "源文件仍在、归档目标不存在：重新 prepare 归档计划后重试"
    elif not source_exists and dest_exists and fingerprint_ok:
        action = "complete_registration"
        safe = True
        hint = "文件已在归档位置且指纹吻合：可安全补登记为 archived"
    elif not source_exists and dest_exists:
        action = "manual_conflict"
        safe = False
        hint = "归档文件存在但指纹无法确认，需人工核对"
    elif source_exists and dest_exists:
        action = "manual_conflict"
        safe = False
        hint = "源与归档目标同时存在：请人工确认保留哪一份，BioFlow 不覆盖"
    else:
        action = "manual_missing"
        safe = False
        hint = "源与归档目标都不存在：需要从备份恢复"
    return {
        "kind": "file_operation",
        "plan_id": op["plan_id"],
        "artifact_id": op["artifact_id"],
        "old_relpath": op["old_relpath"],
        "archive_relpath": op["archive_relpath"],
        "phase": op["phase"],
        "action": action,
        "safe_to_apply": safe,
        "hint": hint,
    }


def scan(session: Session) -> dict[str, Any]:
    repo = session.repo
    items: list[dict[str, Any]] = []
    in_flight_artifacts: set[str] = set()
    for plan in repo.plans():
        if plan["status"] not in {"applying", "partial", "failed"}:
            continue
        for op in repo.file_operations(plan["id"]):
            items.append(_classify(session, op))
            if op["artifact_id"]:
                in_flight_artifacts.add(op["artifact_id"])

    for artifact in repo.artifacts():
        if artifact["id"] in in_flight_artifacts:
            continue
        path = session.root / artifact["relpath"]
        if artifact["storage_status"] == "present" and not path.exists():
            items.append(
                {
                    "kind": "missing_artifact",
                    "artifact_id": artifact["id"],
                    "relpath": artifact["relpath"],
                    "action": "mark_missing",
                    "safe_to_apply": True,
                    "hint": "文件缺失：可标记为 missing；结论是否失效需另行 run invalidate",
                }
            )
        elif (
            artifact["storage_status"] == "present"
            and path.exists()
            and artifact["fingerprint"]
            and not fingerprint_matches(artifact["fingerprint"], path)
        ):
            items.append(
                {
                    "kind": "fingerprint_drift",
                    "artifact_id": artifact["id"],
                    "relpath": artifact["relpath"],
                    "action": "manual_review",
                    "safe_to_apply": False,
                    "hint": "文件被外部改写：recover 不会刷新指纹；请核对后失效旧运行并登记新版本",
                }
            )
    return {
        "items": items,
        "safe_count": sum(1 for i in items if i["safe_to_apply"]),
        "manual_count": sum(1 for i in items if not i["safe_to_apply"]),
        "base_revision": session.revision,
        "note": "recover 只修补可证明一致的状态；不移动、不删除文件，不自动失效科研结论",
    }


def apply(session: Session) -> dict[str, Any]:
    preview = scan(session)
    applied: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = list(
        item for item in preview["items"] if not item["safe_to_apply"]
    )
    touched_plans: set[str] = set()

    with session.write() as tx:
        repo = Repository(tx.conn)
        for item in preview["items"]:
            if not item["safe_to_apply"]:
                continue
            if item["kind"] == "file_operation":
                repo.update_file_operation(
                    _operation_id(repo, item), phase="moved"
                )
                repo.update_artifact(item["artifact_id"], storage_status="archived")
                touched_plans.add(item["plan_id"])
                applied.append(item)
                session.event(
                    tx,
                    "recovery_registration_completed",
                    target_type="artifact",
                    target_id=item["artifact_id"],
                    payload={"plan_id": item["plan_id"],
                             "archive_relpath": item["archive_relpath"]},
                )
            elif item["kind"] == "missing_artifact":
                repo.update_artifact(item["artifact_id"], storage_status="missing")
                applied.append(item)
                session.event(
                    tx,
                    "recovery_marked_missing",
                    target_type="artifact",
                    target_id=item["artifact_id"],
                    payload={"relpath": item["relpath"]},
                )
        for plan_id in sorted(touched_plans):
            operations = repo.file_operations(plan_id)
            done = all(op["phase"] in {"moved", "restored"} for op in operations)
            if done:
                repo.update_plan(plan_id, status="applied")
                applied.append({"kind": "plan", "plan_id": plan_id, "action": "mark_applied"})
            else:
                repo.update_plan(plan_id, status="partial")
        if applied:
            session.event(
                tx,
                "recovery_applied",
                target_type="project",
                payload={"applied": len(applied), "skipped": len(skipped)},
            )
    return {
        "applied": applied,
        "skipped": skipped,
        "status": "applied" if applied else "noop",
        "revision": session.revision,
        "note": "未处理项仍需人工决定；本命令未触碰任何文件",
    }


def _operation_id(repo: Repository, item: dict[str, Any]) -> str:
    for op in repo.file_operations(item["plan_id"]):
        if (
            op["artifact_id"] == item["artifact_id"]
            and op["archive_relpath"] == item["archive_relpath"]
        ):
            return op["id"]
    raise KeyError(item["artifact_id"])
