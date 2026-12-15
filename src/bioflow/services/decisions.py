"""Task-scoped proposed choices. Only a human CLI review can adopt a proposal."""

from ..core.errors import ConflictError, SafetyError, UsageError
from ..core.models import DecisionSpec
from ..storage.repositories import Repository
from . import task_identity
from .eligibility import assess_runs


def _scope(task):
    return {key: task[key] for key in ("task_id", "step_id", "epoch", "module_id", "branch_id")}


def _selected(repo, task, rows=None):
    if rows is None:
        rows = repo.decisions_for(task["task_id"])
    accepted = [r for r in rows if r["review_status"] == "accepted" and _scope(r) == _scope(task)]
    replaced = {r["supersedes_id"] for r in accepted}
    heads = [r for r in accepted if r["id"] not in replaced]
    if len(heads) > 1 or (accepted and not heads):
        raise ConflictError("决策替代关系不明确，请核对历史")
    return heads[0] if heads else None


def _verify_target(repo, task, supersedes_id):
    chosen = _selected(repo, task)
    if (chosen["id"] if chosen else None) != supersedes_id:
        raise ConflictError(
            "请核对当前任务的原决策并指定 supersedes_id",
            details={"current_id": chosen["id"] if chosen else None},
        )


def _version(repo, rid):
    run = repo.run(rid)
    return {"run_id": rid, "version": run["version"], "node_id": run["node_id"]}


def propose(session, spec: DecisionSpec):
    with session.write() as tx:
        repo = Repository(tx.conn)
        task = task_identity.current(repo, spec.task_id)["task"]
        _verify_target(repo, task, spec.supersedes_id)
        if task["task_status"] != "open":
            raise ConflictError("请先显式重开任务")
        if spec.run_id in spec.alternatives or len(set(spec.alternatives)) != len(
            spec.alternatives
        ):
            raise UsageError("候选运行不可重复或与所选运行相同")
        target = _version(repo, spec.run_id)
        if task["module_id"] and repo.node(target["node_id"])["module_id"] != task["module_id"]:
            raise ConflictError("运行不属于当前任务模块")
        if task["branch_id"]:
            from .branches import branch_closure

            if spec.run_id not in branch_closure(session, task["branch_id"]):
                raise ConflictError("运行不属于当前任务分支")
        evidence = {
            **_scope(task),
            "node_id": target["node_id"],
            "version": target["version"],
            "alternatives": [_version(repo, r) for r in spec.alternatives],
            "artifact_ids": sorted({a["id"] for a in repo.refs_of_run(spec.run_id)}),
            "supersedes_id": spec.supersedes_id,
            "proposed_by": session.actor,
        }
        row = repo.insert_decision(spec.run_id, task["branch_id"], spec.reason, evidence)
        session.event(
            tx,
            "decision_proposed",
            target_type="decision",
            target_id=row["id"],
            payload={"task_id": spec.task_id, "run_id": spec.run_id},
        )
        return row


def _risks(session, row):
    repo = session.repo
    run = repo.find_run(row["run_id"])
    if not run or row["version"] != run["version"] or row["node_id"] != run["node_id"]:
        return ["evidence_version_changed"]
    refs = repo.refs_of_run(run["id"])
    if sorted({a["id"] for a in refs}) != row["artifact_ids"]:
        return ["evidence_binding_changed"]
    if row["branch_id"] and repo.branch(row["branch_id"])["status"] == "rejected":
        return ["branch_rejected"]
    return assess_runs(session, {run["id"]}, known_refs={run["id"]: refs})[run["id"]]["reasons"][
        "reusable"
    ]


def review(session, key, *, accept, confirm):
    if session.interface != "cli":
        raise SafetyError("仅允许在本地交互终端人工审阅")
    shown = session.repo.decision(key)
    if shown["review_status"] != "exploratory":
        raise ConflictError("该建议已审阅")
    if confirm(dict(shown)) is not True:
        raise SafetyError("未收到人工确认")
    with session.write() as tx:
        repo = Repository(tx.conn)
        row = repo.decision(key)
        if row != shown:
            raise ConflictError("建议在审阅期间发生变化")
        if accept:
            task = task_identity.current(repo, row["task_id"])["task"]
            if _scope(task) != _scope(row) or task["task_status"] != "open":
                raise ConflictError("任务范围已变化")
            _verify_target(repo, task, row["supersedes_id"])
            if reasons := _risks(session, row):
                raise ConflictError("所选运行仍需复核", details={"reasons": reasons})
        status = "accepted" if accept else "rejected"
        result = repo.review_decision(key, status, session.actor)
        session.event(
            tx,
            "decision_reviewed",
            target_type="decision",
            target_id=key,
            payload={"review_status": status, "task_id": row["task_id"]},
        )
        return result


def history(session, task_id):
    task = task_identity.select(session.repo, task_id)
    if not task:
        raise UsageError("请指定已有任务 ID")
    rows = session.repo.decisions_for(task_id)
    scope = task["task"]
    chosen = _selected(session.repo, scope, rows)
    head_id = chosen["id"] if chosen else None
    reasons = []
    try:
        task_identity.current(session.repo, task_id)
    except ConflictError:
        reasons = ["task_replaced"]
        pending = []
        chosen = None
    else:
        pending = [
            r
            for r in rows
            if r["review_status"] == "exploratory"
            and _scope(r) == _scope(scope)
            and scope["task_status"] == "open"
            and r["supersedes_id"] == head_id
        ]
        if chosen and (reasons := _risks(session, chosen)):
            chosen = None
    pending_ids = {r["id"] for r in pending}
    return {
        "current": chosen,
        "needs_review": reasons,
        "history": [r for r in rows if r is not chosen and r["id"] not in pending_ids],
        "proposals": pending,
    }


def handoff(session, task):
    if not task.get("task_id"):
        return {}
    data = history(session, task["task_id"])
    row = data["current"]
    result = {}
    if row and _scope(task) == _scope(row):
        result["decision"] = {k: row[k] for k in ("id", "run_id", "version", "reason", "reviewer")}
    reasons = list(data["needs_review"])
    pending = [p for p in data["proposals"] if _scope(p) == _scope(task)]
    if pending:
        reasons.append("pending_human_review")
        result["pending_count"] = len(pending)
        if len(pending) == 1:
            result["pending_decision"] = {
                k: pending[0][k] for k in ("id", "run_id", "review_status")
            }
    if reasons:
        result["decision_review"] = reasons
    return result
