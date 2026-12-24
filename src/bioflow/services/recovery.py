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

from ..core.errors import BioFlowError, ConflictError
from ..core.fingerprints import fingerprint_matches
from ..core.paths import resolve_project_path
from ..runtime import Session
from ..storage.repositories import Repository
from .artifacts import artifact_availability, digest_allowed, reuse_issue


def _classify(session: Session, op: dict[str, Any]) -> dict[str, Any]:
    plan = session.repo.plan(op["plan_id"])
    restore = plan["kind"] == "restore" or (
        plan["kind"] == "version_switch"
        and op["artifact_id"] in plan["plan"]["restore_ids"]
    )
    artifact = session.repo.find_artifact(op["artifact_id"]) if op["artifact_id"] else None
    source_exists = dest_exists = True
    fingerprint_ok = False
    try:
        original = resolve_project_path(session.root, op["old_relpath"])
        archive = resolve_project_path(session.root, op["archive_relpath"], allow_metadata=True)
        archive.relative_to(session.root / ".bioflow/trash")
        source, dest = (archive, original) if restore else (original, archive)
        source_exists, dest_exists = source.exists(), dest.exists()
        fingerprint_ok = bool(
            artifact
            and artifact["relpath"] == op["old_relpath"]
            and artifact["fingerprint"] == op["expected_fingerprint"]
            and artifact["storage_status"] in {"present", "archived"}
            and not artifact["protected"]
            and artifact["ownership"] == "owned"
            and digest_allowed(original, artifact["kind"], artifact["fingerprint"].get("size"))
            and dest_exists
            and dest.stat().st_nlink == 1
            and fingerprint_matches(artifact["fingerprint"], dest, strong=True)
        )
    except (BioFlowError, OSError, ValueError):
        source_exists = dest_exists = True
    if source_exists and not dest_exists:
        action = "retry_move"
        safe = False
        hint = "未完成移动，须核验后重新准备相应计划"
    elif dest_exists and op["phase"] in {"moved", "restored"}:
        safe = bool(
            not source_exists
            and fingerprint_ok
            and artifact
            and op["phase"] == ("restored" if restore else "moved")
            and artifact["storage_status"] == ("present" if restore else "archived")
        )
        action = "confirm_registration" if safe else "manual_conflict"
        hint = "已登记，只核对计划状态" if safe else "登记与文件不一致，需人工核对"
    elif (
        not source_exists
        and dest_exists
        and fingerprint_ok
        and op["phase"] in {"pending", "failed"}
        and artifact["storage_status"] == ("archived" if restore else "present")
    ):
        action = "complete_registration"
        safe = True
        hint = "目标位置与原强指纹吻合，可以补登记"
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
        "operation_id": op["id"],
        "restore": restore,
        "error": op["error"],
        "plan_id": op["plan_id"],
        "artifact_id": op["artifact_id"],
        "old_relpath": op["old_relpath"],
        "archive_relpath": op["archive_relpath"],
        "phase": op["phase"],
        "action": action,
        "safe_to_apply": safe,
        "hint": hint,
    }


def _journal_matches(plan, ops):
    """The frozen batch is authoritative, including missing and duplicate intents."""
    from .plans import plan_digest

    body = plan["plan"]
    items = body.get("items", [])
    if not ops or len(items) != len(ops) or len({op["artifact_id"] for op in ops}) != len(ops):
        return False
    if plan_digest(plan["kind"], plan["base_revision"], plan["request"], body) != plan["digest"]:
        return False
    return all(
        item.get("artifact_id") == op["artifact_id"]
        and item.get("relpath") == op["old_relpath"]
        and item.get("archive_relpath") == op["archive_relpath"]
        and item.get("fingerprint") == op["expected_fingerprint"]
        for item, op in zip(items, ops, strict=True)
    )


def scan(session: Session) -> dict[str, Any]:
    repo = session.repo
    items: list[dict[str, Any]] = []
    in_flight_artifacts: set[str] = set()
    revision = session.revision
    for plan in repo.plans():
        if plan["status"] not in {"applying", "partial", "failed"}:
            continue
        if plan["kind"] not in {"archive", "restore", "version_switch"}:
            continue
        ops = repo.file_operations(plan["id"])
        in_flight_artifacts.update(op["artifact_id"] for op in ops)
        in_flight_artifacts.update(
            item.get("artifact_id") for item in plan["plan"].get("items", [])
        )
        if not _journal_matches(plan, ops):
            items.append(
                {
                    "kind": "missing_intent" if not ops else "journal_conflict",
                    "plan_id": plan["id"],
                    "safe_to_apply": False,
                    "action": "manual_conflict",
                }
            )
            continue
        batch = [_classify(session, op) for op in ops]
        # Recheck committed rows even in a partial batch. A partial plan must
        # not be closed over an inconsistent destination or bumped on each scan.
        incomplete = any(not row["safe_to_apply"] for row in batch)
        for row in batch:
            if (
                plan["status"] == "partial"
                and incomplete
                and row["action"] == "confirm_registration"
            ):
                continue
            items.append(row)

    for artifact in repo.artifacts():
        if artifact["id"] in in_flight_artifacts:
            continue
        path = session.root / artifact["relpath"]
        if artifact["storage_status"] == "archived" and (path.exists() or path.is_symlink()):
            items.append(
                {
                    "kind": "unexpected_original",
                    "artifact_id": artifact["id"],
                    "safe_to_apply": False,
                    "action": "manual_conflict",
                }
            )
        if artifact["storage_status"] != "present":
            continue
        observation = artifact_availability(session.root, artifact)
        issue = reuse_issue(artifact, observation)
        if issue == "missing_on_disk" and not path.exists() and not path.is_symlink():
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
        elif issue:
            drift = issue == "fingerprint_changed"
            items.append(
                {
                    "kind": "fingerprint_drift" if drift else "integrity_unverified",
                    "reason": issue,
                    "artifact_id": artifact["id"],
                    "relpath": artifact["relpath"],
                    "action": "manual_review",
                    "safe_to_apply": False,
                    "hint": "登记指纹冲突，请复核旧版本"
                    if drift
                    else "完整性未核实，续用前请人工复核",
                }
            )
    return {
        "items": items,
        "safe_count": sum(1 for i in items if i["safe_to_apply"]),
        "manual_count": sum(1 for i in items if not i["safe_to_apply"]),
        "base_revision": revision,
        "note": "recover 只修补可证明一致的状态；不移动、不删除文件，不自动失效科研结论",
    }


def prepare(session):
    from .plans import prepare_plan

    preview = scan(session)
    if not preview["safe_count"]:
        return {
            "status": "noop",
            "applied": [],
            "skipped": preview["items"],
            "revision": session.revision,
        }
    return {
        "plan": prepare_plan(
            session,
            kind="recover",
            request={},
            plan=preview,
            expected_revision=preview["base_revision"],
        )
    }


def apply(session: Session) -> dict[str, Any]:
    """Explicit local repair. Freeze and compare the entire scan before registration."""
    from .plans import apply_plan

    prepared = prepare(session)
    if "plan" not in prepared:
        return prepared
    p = prepared["plan"]
    return apply_plan(session, p["id"], digest=p["digest"])


def apply_frozen(session, tx, preview):
    if scan(session) != preview:
        raise ConflictError("修补范围或文件已变化，须重新预览")
    applied: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = list(
        item for item in preview["items"] if not item["safe_to_apply"]
    )
    touched_plans: set[str] = set()
    confirmed = []

    repo = Repository(tx.conn)
    for item in preview["items"]:
        if not item["safe_to_apply"]:
            continue
        if item["kind"] == "file_operation":
            if item["action"] == "confirm_registration":
                touched_plans.add(item["plan_id"])
                confirmed.append(item["operation_id"])
                continue
            # A historic repair may already have an audit receipt even if
            # its status projection was rolled back. Never emit it twice.
            recorded = any(
                e["action"]
                in {"artifact_archived", "artifact_restored", "recovery_registration_completed"}
                and (
                    e["payload"].get("operation_id") == item["operation_id"]
                    or (
                        e["action"] == "recovery_registration_completed"
                        and e["payload"].get("plan_id") == item["plan_id"]
                    )
                )
                for e in repo.events(target_id=item["artifact_id"], limit=-1)
            )
            repo.update_file_operation(
                item["operation_id"], phase="restored" if item["restore"] else "moved"
            )
            repo.update_artifact(
                item["artifact_id"], storage_status="present" if item["restore"] else "archived"
            )
            touched_plans.add(item["plan_id"])
            applied.append(item)
            session.event(
                tx,
                "recovery_state_reconciled" if recorded else "recovery_registration_completed",
                target_type="artifact",
                target_id=item["artifact_id"],
                payload={
                    "plan_id": item["plan_id"],
                    "operation_id": item["operation_id"],
                    "archive_relpath": item["archive_relpath"],
                },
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
        done = done and not any(item.get("plan_id") == plan_id for item in skipped)
        if done:
            plan = repo.plan(plan_id)
            if plan["kind"] == "version_switch":
                from .versions import select

                select(session, tx, plan)
            repo.update_plan(plan_id, status="applied")
            applied.append({"kind": "plan", "plan_id": plan_id, "action": "mark_applied"})
        else:
            repo.update_plan(plan_id, status="partial")
            applied.append({"kind": "plan", "plan_id": plan_id, "action": "mark_partial"})
        session.event(
            tx,
            "recovery_plan_reconciled",
            target_type="plan",
            target_id=plan_id,
            payload={"status": "applied" if done else "partial"},
        )
    if applied:
        session.event(
            tx,
            "recovery_applied",
            target_type="project",
            payload={"applied": len(applied), "skipped": len(skipped)},
        )
    return {
        "confirmed_operation_ids": confirmed,
        "applied": applied,
        "skipped": skipped,
        "status": "applied" if applied else "noop",
        "revision": tx.revision,
        "note": "未处理项仍需人工决定；本命令未触碰任何文件",
    }
