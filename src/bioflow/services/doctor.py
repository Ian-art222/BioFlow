"""Diagnostics and recovery guidance.

``doctor`` never repairs silently: it reports what it found and the exact next
command (or manual step) needed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core.fingerprints import fingerprint_matches
from ..core.locking import ProjectLock
from ..core.policy import load_policy
from ..runtime import CONFIG_FILE, STATE_DIR, Session
from ..storage.repositories import Repository
from .cleanup import trash_usage


def _recovery_for_operation(session: Session, op: dict[str, Any]) -> dict[str, Any]:
    source = session.root / op["old_relpath"]
    dest = session.root / op["archive_relpath"]
    source_exists = source.exists()
    dest_exists = dest.exists()
    if source_exists and not dest_exists:
        action = "retry_move"
        hint = "源文件仍在、归档目标不存在：可重新 prepare 归档计划后重试"
    elif not source_exists and dest_exists:
        action = "complete_registration"
        hint = "文件已移动但数据库未更新：可按归档路径补登记（doctor 仅报告，不自动改库）"
    elif source_exists and dest_exists:
        action = "manual_conflict"
        hint = "源与目标同时存在：请人工确认保留哪一份，BioFlow 不会覆盖"
    else:
        action = "manual_missing"
        hint = "源与目标都不存在：需要人工根据备份恢复"
    return {
        "plan_id": op["plan_id"],
        "artifact_id": op["artifact_id"],
        "old_relpath": op["old_relpath"],
        "archive_relpath": op["archive_relpath"],
        "phase": op["phase"],
        "error": op["error"],
        "action": action,
        "hint": hint,
    }


def run_doctor(session: Session) -> dict[str, Any]:
    repo: Repository = session.repo
    errors: list[str] = []
    warnings: list[str] = []
    details: dict[str, Any] = {}

    # database
    integrity = session.db.integrity_check()
    fk = session.db.foreign_key_violations()
    details["database"] = {
        "path": str(session.db.path),
        "integrity_problems": integrity,
        "foreign_key_violations": fk,
        "revision": session.revision,
        "schema_version": session.meta["schema_version"],
    }
    if integrity:
        errors.append("数据库完整性检查失败")
    if fk:
        errors.append(f"外键约束冲突 {len(fk)} 处")

    # policy
    try:
        bundle = load_policy(session.root)
        details["policy"] = {"sources": bundle.sources, "ok": True}
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        errors.append(f"项目规范加载失败: {exc}")
        details["policy"] = {"ok": False, "error": str(exc)}

    # modules
    module_issues = []
    for module in repo.modules():
        path = session.root / module["relpath"]
        if not path.is_dir():
            module_issues.append({"module": module["name"], "issue": "目录不存在"})
    details["modules"] = {"missing": module_issues}
    if module_issues:
        warnings.append(f"{len(module_issues)} 个模块目录在磁盘上不存在")

    # artifacts
    present_missing = []
    drifted = []
    for artifact in repo.artifacts():
        path = session.root / artifact["relpath"]
        if artifact["storage_status"] == "present" and not path.exists():
            present_missing.append({"id": artifact["id"], "relpath": artifact["relpath"]})
        elif (
            artifact["storage_status"] == "present"
            and path.exists()
            and artifact["fingerprint"]
            and not fingerprint_matches(artifact["fingerprint"], path)
        ):
            drifted.append({"id": artifact["id"], "relpath": artifact["relpath"]})
    details["artifacts"] = {
        "missing": present_missing,
        "fingerprint_drift": drifted,
        "total": len(repo.artifacts()),
    }
    if present_missing:
        errors.append(f"{len(present_missing)} 个 present 成果文件缺失")
    if drifted:
        warnings.append(f"{len(drifted)} 个成果文件指纹变化（可能被外部改写）")

    # unfinished runs
    stuck = [
        {"id": r["id"], "status": r["execution_status"], "started_at": r["started_at"]}
        for r in repo.runs()
        if r["execution_status"] in {"registered", "running"}
    ]
    details["unfinished_runs"] = stuck
    if stuck:
        warnings.append(f"{len(stuck)} 个运行处于 registered/running 状态，未登记完成")

    # plans and file operations
    plans = repo.plans()
    in_flight = [p for p in plans if p["status"] in {"applying", "partial", "failed"}]
    recovery = []
    for plan in in_flight:
        for op in repo.file_operations(plan["id"]):
            recovery.append(_recovery_for_operation(session, op))
    details["plans"] = {
        "prepared": len([p for p in plans if p["status"] == "prepared"]),
        "in_flight": [{"id": p["id"], "kind": p["kind"], "status": p["status"]} for p in in_flight],
        "recovery": recovery,
    }
    if in_flight:
        warnings.append(f"{len(in_flight)} 个计划未完成（applying/partial/failed），见 recovery")
    if recovery:
        errors.append("存在未完成的文件操作，需要人工按 recovery 建议处理")

    # lock
    lock_path = session.root / STATE_DIR / "lock"
    details["lock"] = {"path": str(lock_path), "holder": ProjectLock.holder(lock_path)}

    # trash / disk
    details["trash"] = trash_usage(session)

    # search index (optimisation; stale is a warning, never an error)
    from . import index as index_service

    index_info = index_service.stats(session)
    details["search_index"] = index_info
    if index_info.get("stale"):
        warnings.append("检索索引落后于当前 revision，运行 bioflow index rebuild 可重建")

    # formal documents
    policy = session.policy
    details["documents"] = {}
    for kind, rel in (("progress", policy.documents.progress), ("parameters", policy.documents.parameters)):
        path = Path(session.root / rel)
        latest = repo.latest_document_export(kind, rel)
        details["documents"][kind] = {
            "path": rel,
            "exists": path.exists(),
            "last_export": latest["timestamp"] if latest else None,
            "sha256": latest["sha256"] if latest else None,
        }
        if path.exists() and latest is None:
            warnings.append(f"{rel} 尚未经 BioFlow 显式更新，内容可能过时")

    if not (session.root / CONFIG_FILE).exists():
        errors.append("bioflow.yaml 缺失")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "details": details,
        "checked_at_revision": session.revision,
    }


def backup_database(session: Session, destination: str | Path) -> dict[str, Any]:
    dest = Path(destination)
    path = session.db.backup(dest)
    return {"backup": str(path), "bytes": path.stat().st_size}
