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
from . import decisions, task_identity
from .artifacts import artifact_availability, artifact_decision
from .context_delta import export_marks
from .eligibility import assess_runs


def save_checkpoint(
    session: Session,
    spec: CheckpointSpec,
    *,
    context_token: str | None = None,
    memory_token: str | None = None,
) -> dict[str, Any]:
    with session.write() as tx:
        return save_checkpoint_in_tx(
            session, tx, spec, context_token=context_token, memory_token=memory_token
        )


def save_checkpoint_in_tx(
    session: Session,
    tx: WriteTx,
    spec: CheckpointSpec,
    *,
    context_token: str | None = None,
    memory_token: str | None = None,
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

    if "token_usage" in spec.evidence:
        from .token_usage import check_checkpoint

        check_checkpoint(session, spec.session_key, spec.evidence["token_usage"])
    latest, identity = task_identity.bind(session, repo, spec)
    task = {
        **identity,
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
    if context_token is not None:
        task["context_token"] = context_token
        task["_context_marks"] = export_marks(context_token, session.project_id, spec, task)
    if memory_token is not None:
        task["memory_token"] = memory_token
        task["_memory_marks"] = export_marks(memory_token, session.project_id, spec, task, memory=True)
    from .task_memory import rollup

    synopsis = rollup(latest, spec, task)
    if synopsis:
        task["_rollup"] = synopsis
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
        payload={"session_key": spec.session_key, "task": spec.task, **identity},
    )
    from . import index as index_service

    index_service.refresh_checkpoint(tx, checkpoint_id)
    return session.repo.checkpoint(checkpoint_id)


def _artifact_view(
    session: Session, repo: Repository, artifact: dict[str, Any], *, checks: dict
) -> dict[str, Any]:
    observed = artifact_availability(session.root, artifact)
    exists, unavailable_reason = observed
    producer_id = artifact["producing_run_id"]
    producer = repo.find_run(producer_id) if producer_id else None
    if unavailable_reason is None and producer_id and (producer is None or not is_usable(producer)):
        unavailable_reason = "producer_unusable"
    if producer_id and producer_id not in checks:
        checks.update(assess_runs(session, {producer_id}))
    return {
        **artifact_decision(artifact, observed, checks),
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
    session: Session,
    *,
    session_key: str,
    task_id: str | None = None,
    module_id: str | None = None,
    branch_id: str | None = None,
    detail: str = "full",
    max_chars: int | None = None,
    since: str | None = None,
    since_file=None,
    compare_session: str | None = None,
    compact_runs: bool = False,
) -> dict[str, Any] | None:
    """Return the latest handoff and the live facts needed to continue its runs."""
    session_key = session_key.strip()
    if not session_key:
        raise UsageError("恢复任务时请提供会话键")
    if compare_session is not None:
        compare_session = compare_session.strip()
        if not compare_session or compare_session == session_key or detail != "memory":
            raise UsageError("compare_session 仅允许 memory 比较其他会话")
    if detail == "usage" and task_id is not None:
        raise UsageError("用量按会话统计，不支持任务筛选")
    if detail == "usage":
        from . import token_usage

        if max_chars is not None or since is not None or since_file is not None:
            raise UsageError("用量统计不使用记忆增量或字符预算")
        return token_usage.report(
            session, session_key=session_key, module_id=module_id, branch_id=branch_id
        )
    revision = session.revision
    repo = session.repo
    checkpoint = task_identity.select(
        repo, task_id, session_key=session_key,
        module_id=module_id,
        branch_id=branch_id,
        include_context=detail == "memory" and since is not None and since != "start",
    )
    if checkpoint is None:
        return None

    if tid := checkpoint["task"].get("task_id"):
        task_identity.current(repo, tid)
    if detail == "memory":
        from . import task_memory
        from .token_usage import adaptive_budget

        budget = min(session.policy.context.max_chars, 2000) if max_chars is None else max_chars
        recovery_limit = None
        if max_chars is None and since is None and since_file is None:
            if compact_runs:
                recovery_limit = budget
            budget = adaptive_budget(
                session,
                session_key,
                budget,
                checkpoint=checkpoint,
                scoped=bool(module_id or branch_id),
            )
        return task_memory.project(
            session,
            checkpoint,
            budget=budget,
            compare_session=compare_session,
            compact_runs=compact_runs,
            recovery_limit=recovery_limit,
            since=since,
            since_file=since_file,
            scope=(session_key, module_id, branch_id),
            revision=revision,
        )
    if detail != "full" or max_chars is not None or since is not None or since_file is not None:
        raise UsageError("detail 取 full、memory 或 usage，预算和增量只适用于 memory")

    task = checkpoint["task"]
    checks = assess_runs(session, set(task.get("run_ids", [])))
    runs = []
    warnings = []
    referenced_artifacts: set[str] = set()
    for run_id in dict.fromkeys(task.get("run_ids", [])):
        run = repo.find_run(run_id)
        if run is None:
            warnings.append(f"检查点引用的运行 {run_id[:8]} 已不存在")
            continue
        if not checks[run_id]["reusable"]:
            warnings.append(f"运行 {run_id[:8]} 续用前须复核，详见 eligibility")
        refs = {"input": [], "output": []}
        for artifact in repo.refs_of_run(run_id):
            role = artifact["ref_role"]
            if role in refs:
                refs[role].append(_artifact_view(session, repo, artifact, checks=checks))
                referenced_artifacts.add(artifact["id"])
        jobs = [
            {key: job[key] for key in ("scheduler", "job_id", "status", "observed_at", "log_path")}
            for job in repo.external_jobs(run_id=run_id)
        ]
        runs.append(
            {
                "run_id": run_id,
                "eligibility": checks[run_id],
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
            }
        )

    artifacts = []
    for artifact_id in dict.fromkeys(task.get("artifact_ids", [])):
        if artifact_id in referenced_artifacts:
            continue
        artifact = repo.find_artifact(artifact_id)
        if artifact is None:
            warnings.append(f"检查点引用的成果 {artifact_id[:8]} 已不存在")
            continue
        entry = _artifact_view(session, repo, artifact, checks=checks)
        if not entry["available"] or entry.get("review_reasons"):
            warnings.append(f"成果 {artifact['relpath']} 续用前须复核")
        artifacts.append(entry)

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
        **task_identity.fields(task),
        **decisions.handoff(session, task),
        "completed_steps": task.get("completed_steps", []),
        "next_steps": task.get("next_steps", []),
        "open_errors": task.get("open_errors", []),
        "runs": runs,
        "artifacts": artifacts,
        "warnings": warnings,
    }


def show_checkpoint(
    session: Session,
    *,
    checkpoint_id: str | None = None,
    task_id: str | None = None,
    task_name: str | None = None,
    session_key: str | None = None,
    module_id: str | None = None,
    branch_id: str | None = None,
) -> dict[str, Any] | None:
    repo = session.repo
    if checkpoint_id is not None and any(
        value is not None for value in (session_key, module_id, branch_id, task_id, task_name)
    ):
        raise UsageError("请使用检查点 ID 或范围筛选")
    if module_id is not None:
        repo.module(module_id)
    if branch_id is not None:
        repo.branch(branch_id)
    if task_name is not None:
        if task_id is not None or not task_name.strip():
            raise UsageError("请单独指定非空任务名以列出候选")
        return {"candidates": task_identity.candidates(
            repo, task_name, session_key=session_key, module_id=module_id, branch_id=branch_id
        )}
    checkpoint = (
        repo.checkpoint(checkpoint_id)
        if checkpoint_id is not None
        else task_identity.select(repo, task_id, session_key=session_key, module_id=module_id, branch_id=branch_id)
    )
    if checkpoint is None:
        return None
    task = {"next_steps": [], **checkpoint["task"]}
    checks = assess_runs(session, set(task.get("run_ids", [])))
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
                "usable": checks[run_id]["reusable"],
                "eligibility": checks[run_id],
                "invalidation_reason": run["invalidation_reason"],
                "external_jobs": repo.external_jobs(run_id=run["id"]),
            }
        )
        if not checks[run_id]["reusable"]:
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
        entry = _artifact_view(session, repo, artifact, checks=checks)
        unavailable_reason = entry["unavailable_reason"]
        if entry.get("review_reasons"):
            warnings.append(f"成果 {artifact['relpath']} 的续用资格须复核")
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
