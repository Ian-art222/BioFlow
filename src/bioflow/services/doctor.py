"""Diagnostics and recovery guidance.

``doctor`` never repairs silently: it reports what it found and the exact next
command (or manual step) needed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core.errors import SafetyError
from ..core.locking import ProjectLock
from ..core.paths import check_no_symlink_components
from ..core.policy import load_policy
from ..runtime import CONFIG_FILE, STATE_DIR, Session
from ..storage.repositories import Repository
from .artifacts import artifact_availability
from .cleanup import trash_usage
from .document_state import document_state
from .recovery import _classify as _recovery_for_operation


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
    artifacts = repo.artifacts()
    for artifact in artifacts:
        path = session.root / artifact["relpath"]
        if artifact["storage_status"] != "present":
            continue
        if not path.exists():
            present_missing.append({"id": artifact["id"], "relpath": artifact["relpath"]})
        elif artifact["fingerprint"] and artifact_availability(session.root, artifact)[1] is not None:
            drifted.append({"id": artifact["id"], "relpath": artifact["relpath"]})
    details["artifacts"] = {
        "missing": present_missing,
        "fingerprint_drift": drifted,
        "total": len(artifacts),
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
    plans = repo.pending_plan_headers()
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

    documents, alerts = document_state(session)
    details["documents"] = {}
    warnings.extend(alert["message"] for alert in alerts)
    for kind in ("progress", "parameters"):
        info = documents[kind]
        details["documents"][kind] = {**info, "last_export": info["last_bioflow_update"]}
        if info["integrity"] == "untracked":
            warnings.append(f"{info['path']} 尚未经 BioFlow 显式更新，内容可能过时")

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
    dest = Path(destination).absolute()
    check_no_symlink_components(Path(dest.anchor), dest)
    resolved = dest.resolve()
    if resolved.is_relative_to(session.root):
        rel = resolved.relative_to(session.root)
        if not rel.parts or rel.parts[0] == STATE_DIR or session.is_protected(rel.as_posix()):
            raise SafetyError("备份不得写入受保护目录或状态目录")
    path = session.db.backup(dest)
    return {"backup": str(path), "bytes": path.stat().st_size}
