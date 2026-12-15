"""Small, live handoff. Saved text is unconfirmed context, never an instruction."""

from __future__ import annotations

from ..core.errors import ConflictError, NotFoundError, UsageError
from . import overview, task_identity
from .checkpoints import _artifact_view


def brief(session, *, session_key=None, checkpoint_id=None, limit=5):
    if not 1 <= limit <= 20:
        raise UsageError("交接摘要的 limit 必须在 1 到 20 之间")
    if session_key is not None and checkpoint_id is not None:
        raise UsageError("请指定会话键或检查点 ID 中的一项")
    if session_key is not None and not session_key.strip():
        raise UsageError("会话键不能为空")
    revision = session.revision
    repo = session.repo
    checkpoint = (
        repo.checkpoint(checkpoint_id)
        if checkpoint_id is not None
        else repo.latest_checkpoint(session_key)
    )
    if checkpoint is None and session_key is not None:
        raise NotFoundError("指定会话没有检查点")
    data = overview.dashboard(session, with_eligibility=True)
    summary = {k: v for k, v in data["health"].items() if k != "issues"}
    report = {
        "project": data["project"],
        "checkpoint": None,
        "changes_since": None,
        "health": summary,
        "impact_counts": data["impact_counts"],
        "focus": [],
        "artifacts": [],
        "truncated": False,
        "note": "检查点是未确认的临时记录。事件统计属于整个项目，文件影响为当前检查结果。",
    }

    def take(values):
        if len(values) > limit:
            report["truncated"] = True
        return values[:limit]

    def clip(value):
        if len(value) > 240:
            report["truncated"] = True
            return value[:239] + "…"
        return value

    rows = {r["run_id"]: r for r in data["runs"]}
    checks = {rid: row["eligibility"] for rid, row in rows.items()}
    latest = {}
    for row in rows.values():
        nid = row["node_id"]
        if nid not in latest or latest[nid]["version"] < row["version"]:
            latest[nid] = row
    if checkpoint:
        task = checkpoint["task"]
        cp = {k: checkpoint[k] for k in ("id", "created_at", "module_id", "branch_id")}
        cp.update(
            {
                **task_identity.fields(task),
                "session_key": clip(checkpoint["session_key"]),
                "task": clip(task["task"]),
                "status": "unconfirmed",
            }
        )
        if "context_token" in task:
            cp["context_token"] = task["context_token"]
        for key in ("completed_steps", "next_steps", "open_errors"):
            cp[key] = [clip(v) for v in take(task.get(key, []))]
        if cp["branch_id"]:
            branch = repo.branch(cp["branch_id"])
            cp["branch_status"] = branch["status"]
        report["checkpoint"] = cp
        report["changes_since"] = repo.checkpoint_changes(cp["id"])
        run_ids = list(dict.fromkeys(task.get("run_ids", [])))
        for aid in take(list(dict.fromkeys(task.get("artifact_ids", [])))):
            artifact = repo.find_artifact(aid)
            if artifact is None:
                report["artifacts"].append(
                    {"artifact_id": aid, "available": False, "unavailable_reason": "missing_record"}
                )
                continue
            view = _artifact_view(session, repo, artifact, checks=checks)
            view["relpath"] = clip(view["relpath"])
            report["artifacts"].append(view)
    else:
        run_ids = [
            r["run_id"] for r in rows.values() if r["execution_status"] in {"registered", "running"}
        ]

    trace = data["impact"]["via"]
    flagged = {i["run_id"] for i in data["health"]["issues"] if i.get("run_id")}
    # The breadth-first predecessor tree ends at a directly referenced run.
    paths = {}
    for change in data["impact"]["files"]:
        for ref in change["references"]:
            paths.setdefault(ref["run_id"], change["path"])
    relevant_paths = set()
    rejected = (report["checkpoint"] or {}).get("branch_status") == "rejected"
    selected = take(run_ids)
    for rid in selected:
        row = rows.get(rid)
        if not row:
            report["focus"].append({"run_id": rid, "missing": True, "usable": False})
            continue
        run = repo.run(rid)
        recent = latest[run["node_id"]]
        jobs = repo.external_jobs(run_id=rid)
        entry = {
            k: row[k]
            for k in (
                "run_id",
                "version",
                "execution_status",
                "validation_status",
                "review_status",
                "validity",
                "input_complete",
            )
        }
        entry.update(
            {
                "node": clip(row["node"]),
                "module": clip(row["module"]),
                "newer_run_id": recent["run_id"] if recent["version"] > row["version"] else None,
                "file_impact": ("direct" if trace[rid] is None else "downstream")
                if rid in trace
                else None,
                "usable": not rejected and row["eligibility"]["reusable"],
                "eligibility": row["eligibility"],
                "needs_review": rejected or not row["eligibility"]["reusable"] or rid in trace or rid in flagged,
                "job_count": len(jobs),
            }
        )
        if rid in trace:
            origin = rid
            while trace[origin] is not None:
                origin = trace[origin]
            path = paths[origin]
            relevant_paths.add(path)
            entry["impact_path"] = clip(path)
        if jobs:
            entry["latest_job"] = {
                k: clip(jobs[0][k]) for k in ("scheduler", "job_id", "status", "observed_at")
            }
        report["focus"].append(entry)
    selected_set = set(selected)

    def priority(issue):
        related = issue.get("run_id") in selected_set or issue.get("path") in relevant_paths
        return (not related, issue["severity"] != "error")

    issues = sorted(data["health"]["issues"], key=priority)
    report["priorities"] = [
        {k: clip(v) if isinstance(v, str) else v for k, v in issue.items()}
        for issue in take(issues)
    ]
    if session.revision != revision:
        raise ConflictError("生成交接摘要期间项目发生变化，请重新读取")
    return report
