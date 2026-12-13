"""Session checkpoints: temporary task facts, never formal scientific progress."""

from __future__ import annotations

from typing import Any

from ..core.errors import UsageError
from ..core.ids import now_iso
from ..core.models import CheckpointSpec
from ..core.state_rules import is_usable
from ..runtime import Session
from ..storage.database import WriteTx
from ..storage.repositories import Repository
from .artifacts import artifact_availability


def save_checkpoint(session: Session, spec: CheckpointSpec) -> dict[str, Any]:
    with session.write() as tx:
        return save_checkpoint_in_tx(session, tx, spec)


def save_checkpoint_in_tx(
    session: Session, tx: WriteTx, spec: CheckpointSpec
) -> dict[str, Any]:
    repo = Repository(tx.conn)
    if spec.module_id:
        repo.module(spec.module_id)
    if spec.branch_id:
        repo.branch(spec.branch_id)
    for run_id in spec.run_ids:
        repo.run(run_id)
    for artifact_id in spec.artifact_ids:
        repo.artifact(artifact_id)

    task = {
        "task": spec.task,
        "module_id": spec.module_id,
        "branch_id": spec.branch_id,
        "run_ids": spec.run_ids,
        "artifact_ids": spec.artifact_ids,
        "completed_steps": spec.completed_steps,
        "next_steps": spec.next_steps,
        "open_errors": spec.open_errors,
        "evidence": spec.evidence,
        "status": "unconfirmed",
        "note": "检查点是临时会话状态，不构成正式科研结论",
    }
    latest = repo.latest_checkpoint(spec.session_key)
    checkpoint_id = repo.insert_checkpoint(
        {
            "session_key": spec.session_key,
            "module_id": spec.module_id,
            "branch_id": spec.branch_id,
            "task": task,
            "created_at": now_iso(),
            "supersedes_id": latest["id"] if latest else None,
        }
    )
    session.event(
        tx,
        "checkpoint_saved",
        target_type="checkpoint",
        target_id=checkpoint_id,
        payload={"session_key": spec.session_key, "task": spec.task},
    )
    from . import index as index_service

    index_service.refresh_checkpoint(tx, checkpoint_id)
    return session.repo.checkpoint(checkpoint_id)


def _artifact_view(session: Session, repo: Repository, artifact: dict[str, Any]) -> dict[str, Any]:
    exists, unavailable_reason = artifact_availability(session.root, artifact)
    producer_id = artifact["producing_run_id"]
    producer = repo.find_run(producer_id) if producer_id else None
    if unavailable_reason is None and producer_id and (producer is None or not is_usable(producer)):
        unavailable_reason = "producer_unusable"
    return {
        "artifact_id": artifact["id"],
        "relpath": artifact["relpath"],
        "storage_status": artifact["storage_status"],
        "producing_run_id": producer_id,
        "producing_run_version": producer["version"] if producer else None,
        "exists": exists,
        "available": unavailable_reason is None,
        "unavailable_reason": unavailable_reason,
    }


def resume_session(
    session: Session, *, session_key: str, module_id: str | None = None, branch_id: str | None = None,
) -> dict[str, Any] | None:
    """Return the latest handoff and the live facts needed to continue its runs."""
    session_key = session_key.strip()
    if not session_key:
        raise UsageError("恢复任务时请提供会话键")
    repo = session.repo
    checkpoint = repo.latest_checkpoint(session_key, module_id=module_id, branch_id=branch_id)
    if checkpoint is None:
        return None

    task = checkpoint["task"]
    runs = []
    warnings = []
    referenced_artifacts: set[str] = set()
    for run_id in dict.fromkeys(task.get("run_ids", [])):
        run = repo.find_run(run_id)
        if run is None:
            warnings.append(f"检查点引用的运行 {run_id[:8]} 已不存在")
            continue
        refs = {"input": [], "output": []}
        for artifact in repo.refs_of_run(run_id):
            role = artifact["ref_role"]
            if role in refs:
                refs[role].append(_artifact_view(session, repo, artifact))
                referenced_artifacts.add(artifact["id"])
        jobs = [
            {key: job[key] for key in ("scheduler", "job_id", "status", "observed_at", "log_path")}
            for job in repo.external_jobs(run_id=run_id)
        ]
        runs.append({
            "run_id": run_id,
            "node": repo.node(run["node_id"])["logical_name"],
            "version": run["version"],
            "method": run["method"],
            "parameters": run["params"],
            "execution_status": run["execution_status"],
            "exit_code": run["evidence"].get("exit_code"),
            "validity": run["validity"],
            "validation_status": run["validation_status"],
            "review_status": run["review_status"],
            "invalidation_reason": run["invalidation_reason"],
            "input_complete": run["input_complete"],
            "inputs": refs["input"],
            "outputs": refs["output"],
            "external_jobs": jobs,
        })

    artifacts = []
    for artifact_id in dict.fromkeys(task.get("artifact_ids", [])):
        if artifact_id in referenced_artifacts:
            continue
        artifact = repo.find_artifact(artifact_id)
        if artifact is None:
            warnings.append(f"检查点引用的成果 {artifact_id[:8]} 已不存在")
            continue
        artifacts.append(_artifact_view(session, repo, artifact))

    scope = {}
    if checkpoint["module_id"]:
        scope["module_id"] = checkpoint["module_id"]
    if checkpoint["branch_id"]:
        branch = repo.branch(checkpoint["branch_id"])
        scope["branch"] = {key: branch[key] for key in ("id", "name", "status")}
        if branch["status"] == "rejected":
            warnings.append("该检查点所属分支已被拒绝，请核对当前有效分支")
    return {
        **scope,
        "checkpoint_id": checkpoint["id"],
        "session_key": checkpoint["session_key"],
        "task": task["task"],
        "completed_steps": task.get("completed_steps", []),
        "next_steps": task.get("next_steps", []),
        "open_errors": task.get("open_errors", []),
        "runs": runs,
        "artifacts": artifacts,
        "warnings": warnings,
    }


def show_checkpoint(
    session: Session, *,
    checkpoint_id: str | None = None, session_key: str | None = None,
    module_id: str | None = None, branch_id: str | None = None,
) -> dict[str, Any] | None:
    repo = session.repo
    if checkpoint_id is not None and any(value is not None for value in (session_key, module_id, branch_id)):
        raise UsageError("请使用检查点 ID 或范围筛选")
    if module_id is not None:
        repo.module(module_id)
    if branch_id is not None:
        repo.branch(branch_id)
    checkpoint = repo.checkpoint(checkpoint_id) if checkpoint_id is not None else repo.latest_checkpoint(
        session_key, module_id=module_id, branch_id=branch_id
    )
    if checkpoint is None:
        return None
    task = {"next_steps": [], **checkpoint["task"]}
    warnings: list[str] = []
    runs = []
    for run_id in task.get("run_ids", []):
        run = repo.find_run(run_id)
        if run is None:
            warnings.append(f"检查点引用的运行 {run_id[:8]} 已不存在")
            continue
        node = repo.node(run["node_id"])
        runs.append(
            {
                "run_id": run["id"],
                "node": node["logical_name"],
                "version": run["version"],
                "execution_status": run["execution_status"],
                "validation_status": run["validation_status"],
                "validity": run["validity"],
                "review_status": run["review_status"],
                "usable": is_usable(run),
                "invalidation_reason": run["invalidation_reason"],
                "external_jobs": repo.external_jobs(run_id=run["id"]),
            }
        )
        if not is_usable(run):
            warnings.append(
                f"运行 {run_id[:8]} 当前状态 {run['execution_status']}/{run['validity']}/"
                f"{run['review_status']}，不能继续用作有效依据"
            )
    artifacts = []
    for artifact_id in task.get("artifact_ids", []):
        artifact = repo.find_artifact(artifact_id)
        if artifact is None:
            warnings.append(f"检查点引用的成果 {artifact_id[:8]} 已不存在")
            continue
        entry = _artifact_view(session, repo, artifact)
        unavailable_reason = entry["unavailable_reason"]
        if unavailable_reason:
            warnings.append(f"成果 {artifact['relpath']} 当前不可用（{unavailable_reason}）")
        artifacts.append(entry)
    return {
        "checkpoint": checkpoint,
        "task": task,
        "runs": runs,
        "artifacts": artifacts,
        "warnings": warnings,
        "note": "恢复会话前请重新核验上述运行有效性",
    }
