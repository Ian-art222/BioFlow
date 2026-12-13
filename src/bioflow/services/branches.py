"""Exploratory branches: closure, comparison, acceptance and selective pruning.

Two rules drive everything here:

* accepting a branch **never** prunes its siblings;
* pruning never deletes files and never breaks a kept branch - if it would, the
  operation is refused with a conflict report.
"""

from __future__ import annotations

from typing import Any

from ..core.errors import ConflictError, SafetyError, UsageError
from ..core.graph import DependencyGraph
from ..core.ids import now_iso
from ..core.models import BranchStatus
from ..core.state_rules import branch_accept_blockers
from ..runtime import Session
from ..storage.repositories import Repository


def create_branch(
    session: Session,
    *,
    name: str,
    tips: list[str],
    module_id: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    name = name.strip()
    if not name:
        raise UsageError("分支名称不能为空")
    if not tips:
        raise UsageError("分支至少需要一个 tip 运行", recovery_hint="--tip <run-id>")
    repo = session.repo
    if repo.branch_by_name(name):
        raise ConflictError("分支名称已存在", details={"name": name})
    runs = [repo.run(tip) for tip in tips]
    if module_id:
        repo.module(module_id)
    else:
        node = repo.node(runs[0]["node_id"])
        module_id = node["module_id"]
    if dry_run:
        return {"dry_run": True, "name": name, "tips": tips, "module_id": module_id}
    with session.write() as tx:
        repo = Repository(tx.conn)
        branch_id = repo.insert_branch(name=name, module_id=module_id)
        for tip in tips:
            repo.add_tip(branch_id, tip)
        session.event(
            tx,
            "branch_created",
            target_type="branch",
            target_id=branch_id,
            payload={"name": name, "tips": tips},
        )
        branch = repo.branch(branch_id)
    return {"branch": branch, "tips": tips}


def branch_closure(session: Session, branch_id: str) -> set[str]:
    repo = session.repo
    tips = repo.tips(branch_id)
    graph = DependencyGraph(repo.dependency_edges())
    return graph.closure(tips)


def branch_detail(session: Session, ref: str) -> dict[str, Any]:
    repo = session.repo
    branch = repo.branch_by_name(ref) or repo.branch(ref)
    tips = repo.tips(branch["id"])
    closure = branch_closure(session, branch["id"])
    runs = repo.runs(ids=sorted(closure))
    node_names = {n["id"]: n["logical_name"] for n in repo.nodes()}
    tip_runs = repo.runs(ids=tips) if tips else []
    blockers = branch_accept_blockers(tip_runs)
    artifacts: list[dict[str, Any]] = []
    for run in runs:
        artifacts.extend(repo.refs_of_run(run["id"]))
    return {
        "branch": branch,
        "tips": [
            {
                "id": r["id"],
                "node": node_names.get(r["node_id"]),
                "version": r["version"],
                "execution_status": r["execution_status"],
                "validity": r["validity"],
                "review_status": r["review_status"],
            }
            for r in tip_runs
        ],
        "closure_size": len(closure),
        "runs": [
            {
                "id": r["id"],
                "node": node_names.get(r["node_id"]),
                "version": r["version"],
                "method": r["method"],
                "execution_status": r["execution_status"],
                "validity": r["validity"],
                "review_status": r["review_status"],
            }
            for r in runs
        ],
        "artifacts": [
            {"id": a["id"], "relpath": a["relpath"], "kind": a["kind"]} for a in artifacts
        ],
        "accept_blockers": blockers,
        "usable": bool(tips) and not blockers,
    }


def compare_branches(session: Session, refs: list[str]) -> dict[str, Any]:
    if len(refs) < 2:
        raise UsageError("至少需要两个分支进行比较")
    repo = session.repo
    node_names = {n["id"]: n["logical_name"] for n in repo.nodes()}
    entries = []
    for ref in refs:
        detail = branch_detail(session, ref)
        branch = detail["branch"]
        rows = []
        for run_summary in detail["runs"]:
            run = repo.run(run_summary["id"])
            artifacts = repo.refs_of_run(run["id"])
            rows.append(
                {
                    "run_id": run["id"],
                    "node": node_names.get(run["node_id"]),
                    "version": run["version"],
                    "method": run["method"],
                    "params": run["params"],
                    "upstream_run_ids": sorted({
                        ref["parent_run_id"] for ref in repo.dependencies_of(run["id"])
                    }),
                    "inputs": [a["relpath"] for a in artifacts if a["ref_role"] == "input"],
                    "execution_status": run["execution_status"],
                    "validation_status": run["validation_status"],
                    "validity": run["validity"],
                    "review_status": run["review_status"],
                    "outputs": [a["relpath"] for a in artifacts if a["ref_role"] == "output"],
                    "metrics": run["evidence"].get("metrics"),
                    "evidence": run["evidence"],
                }
            )
        entries.append(
            {
                "branch": branch["name"],
                "branch_id": branch["id"],
                "module_id": branch["module_id"],
                "status": branch["status"],
                "tips": detail["tips"],
                "runs": rows,
                "usable": detail["usable"],
                "accept_blockers": detail["accept_blockers"],
            }
        )
    return {
        "branches": entries,
        "shared_run_ids": sorted(set.intersection(*(
            {run["run_id"] for run in entry["runs"]} for entry in entries
        ))),
        "note": "比较只呈现登记事实；方法优劣与取舍由研究者判断",
    }


def prepare_accept(session: Session, ref: str) -> dict[str, Any]:
    from .plans import prepare_plan

    revision = session.revision
    branch = session.repo.branch_by_name(ref) or session.repo.branch(ref)
    detail = branch_detail(session, branch["name"])
    if detail["accept_blockers"]:
        raise ConflictError(
            "分支末端尚未满足接受条件",
            details={"branch": branch["name"], "blockers": detail["accept_blockers"]},
            recovery_hint="末端运行必须 execution_status=succeeded 且 validity=valid",
        )
    if branch["status"] == BranchStatus.ACCEPTED.value:
        raise ConflictError("分支已被接受", details={"branch": branch["name"]})
    plan = prepare_plan(
        session,
        kind="accept",
        expected_revision=revision,
        request={"branch_id": branch["id"], "name": branch["name"]},
        plan={
            "branch_id": branch["id"],
            "name": branch["name"],
            "tips": detail["tips"],
            "closure_size": detail["closure_size"],
            "note": "接受分支不会自动剪枝其他探索分支，也不会自动接受其科学结论",
        },
    )
    return {"branch": branch, "plan": plan}


def accept_branch(session: Session, ref: str) -> dict[str, Any]:
    repo = session.repo
    branch = repo.branch_by_name(ref) or repo.branch(ref)
    detail = branch_detail(session, branch["name"])
    if detail["accept_blockers"]:
        raise ConflictError(
            "分支末端尚未满足接受条件",
            details={"branch": branch["name"], "blockers": detail["accept_blockers"]},
        )
    if branch["status"] == BranchStatus.ACCEPTED.value:
        return {"branch": branch, "already_accepted": True}
    with session.write() as tx:
        repo = Repository(tx.conn)
        _apply_accept(repo, session, tx, branch)
    return {"branch": session.repo.branch(branch["id"]), "already_accepted": False}


def _apply_accept(repo: Repository, session: Session, tx, branch: dict[str, Any]) -> None:
    branch = repo.branch(branch["id"])
    tips = repo.tips(branch["id"])
    tip_runs = repo.runs(ids=tips) if tips else []
    blockers = branch_accept_blockers(tip_runs)
    if blockers:
        raise ConflictError(
            "分支末端尚未满足接受条件",
            details={"branch": branch["name"], "blockers": blockers},
        )
    repo.update_branch(branch["id"], status=BranchStatus.ACCEPTED.value, accepted_at=now_iso())
    session.event(
        tx,
        "branch_accepted",
        target_type="branch",
        target_id=branch["id"],
        payload={"name": branch["name"], "tips": tips},
    )


def preview_prune(
    session: Session,
    refs: list[str],
    *,
    keep: list[str] | None = None,
) -> dict[str, Any]:
    if not refs:
        raise UsageError("请至少指定一个待剪枝分支")
    repo = session.repo
    targets = [repo.branch_by_name(r) or repo.branch(r) for r in refs]
    target_ids = {b["id"] for b in targets}
    accepted = [b for b in targets if b["status"] == BranchStatus.ACCEPTED.value]
    if accepted:
        raise SafetyError(
            "不能剪枝已接受的分支",
            details={"branches": [b["name"] for b in accepted]},
            recovery_hint="如确需放弃，请由用户先显式改变该分支状态",
        )
    requested_keep = [repo.branch_by_name(ref) or repo.branch(ref) for ref in keep or []]
    all_branches = repo.branches()
    overlap = [b for b in requested_keep if b["id"] in target_ids]
    if overlap:
        raise UsageError(
            "同一分支不能既剪枝又保留",
            details={"branches": [b["name"] for b in overlap]},
        )
    keep_branches = [b for b in all_branches if b["id"] not in target_ids]
    graph = DependencyGraph(repo.dependency_edges())
    target_closure: set[str] = set()
    keep_closure: set[str] = set()
    for branch in targets:
        target_closure |= graph.closure(repo.tips(branch["id"]))
    for branch in keep_branches:
        keep_closure |= graph.closure(repo.tips(branch["id"]))
    shared = target_closure & keep_closure
    exclusive = target_closure - keep_closure

    node_names = {n["id"]: n["logical_name"] for n in repo.nodes()}
    node_module = {n["id"]: n["module_id"] for n in repo.nodes()}
    conflicts: list[dict[str, Any]] = []

    # a target tip that is required by a kept branch would break that branch
    for branch in targets:
        for tip in repo.tips(branch["id"]):
            if tip in keep_closure and tip not in (target_closure - keep_closure):
                conflicts.append(
                    {
                        "type": "kept_branch_depends_on_target_tip",
                        "branch": branch["name"],
                        "run_id": tip,
                        "message": "保留分支依赖该分支末端，剪枝会使保留分支失去必要上游",
                    }
                )

    # dependents outside the target closure that rely on exclusive runs
    orphan_dependents = set()
    for run_id in exclusive:
        for child in graph.descendants(run_id):
            if child not in target_closure:
                orphan_dependents.add(child)
    for run_id in sorted(orphan_dependents):
        run = repo.find_run(run_id)
        if run is None:
            continue
        conflicts.append(
            {
                "type": "unowned_dependent",
                "run_id": run_id,
                "node": node_names.get(run["node_id"]),
                "module_id": node_module.get(run["node_id"]),
                "message": "该运行不在待剪枝分支闭包中却依赖待废弃节点，需要用户决定处理范围",
            }
        )

    exclusive_artifacts: dict[str, dict[str, Any]] = {}
    for run_id in exclusive:
        for artifact in repo.refs_of_run(run_id):
            if artifact["ref_role"] != "output":
                continue
            if repo.artifact_reference_count(artifact["id"]) > 0 and _referenced_outside(
                repo, artifact["id"], exclusive
            ):
                continue
            exclusive_artifacts.setdefault(artifact["id"], artifact)

    return {
        "targets": [
            {"id": b["id"], "name": b["name"], "status": b["status"]} for b in targets
        ],
        "keep": [
            {"id": b["id"], "name": b["name"], "status": b["status"]} for b in keep_branches
        ],
        "runs_to_reject": [
            {
                "id": rid,
                "node": node_names.get(repo.run(rid)["node_id"]),
                "version": repo.run(rid)["version"],
                "validity": repo.run(rid)["validity"],
                "review_status": repo.run(rid)["review_status"],
            }
            for rid in sorted(exclusive)
        ],
        "shared_runs_preserved": [
            {
                "id": rid,
                "node": node_names.get(repo.run(rid)["node_id"]),
            }
            for rid in sorted(shared)
        ],
        "artifacts_kept_on_disk": [
            {"id": a["id"], "relpath": a["relpath"], "kind": a["kind"]}
            for a in exclusive_artifacts.values()
        ],
        "conflicts": conflicts,
        "executable": not conflicts,
        "base_revision": session.revision,
        "notes": [
            "剪枝只改变逻辑状态，不删除文件",
            "共享上游与共享脚本一律保留",
            "被失效的运行保留 invalidated 状态与原因，不被剪枝覆盖",
        ],
        "warnings": [
            "存在冲突：请先处理保留分支依赖或未归属下游，或缩小剪枝范围"
        ]
        if conflicts
        else [],
    }


def _referenced_outside(repo: Repository, artifact_id: str, exclusive: set[str]) -> bool:
    for ref in repo.refs_for_artifact(artifact_id):
        if ref["run_id"] not in exclusive:
            return True
    return False


def prepare_prune(
    session: Session, refs: list[str], *, keep: list[str] | None = None
) -> dict[str, Any]:
    from .plans import prepare_plan

    revision = session.revision
    preview = preview_prune(session, refs, keep=keep)
    if preview["conflicts"]:
        return {"plan": None, "preview": preview, "blocked": True}
    plan = prepare_plan(
        session,
        kind="prune",
        expected_revision=revision,
        request={"branches": refs, "keep": keep or []},
        plan=preview,
    )
    return {"plan": plan, "preview": preview, "blocked": False}


def apply_prune(
    session: Session,
    repo: Repository,
    *,
    tx,
    plan: dict[str, Any],
) -> dict[str, Any]:
    payload = plan["plan"]
    targets = payload.get("targets", [])
    # Recompute to guarantee no kept branch is broken by a state change since prepare.
    refs = [t["name"] for t in targets]
    current = preview_prune(session, refs, keep=[k["name"] for k in payload.get("keep", [])])
    if current["conflicts"]:
        raise ConflictError(
            "剪枝计划与当前状态冲突，已拒绝执行",
            details={"conflicts": current["conflicts"]},
        )
    rejected_runs = []
    for branch in targets:
        repo.update_branch(branch["id"], status=BranchStatus.REJECTED.value)
    for run_row in current["runs_to_reject"]:
        run = repo.find_run(run_row["id"])
        if run is None:
            continue
        if run["validity"] == "invalidated":
            continue  # keep the scientific reason; do not overwrite with "rejected"
        repo.update_run(run["id"], review_status="rejected")
        rejected_runs.append(run["id"])
    session.event(
        tx,
        "branch_pruned",
        target_type="branch",
        target_id=",".join(b["id"] for b in targets),
        payload={
            "branches": [b["name"] for b in targets],
            "rejected_runs": rejected_runs,
            "shared_runs_preserved": [r["id"] for r in current["shared_runs_preserved"]],
        },
    )
    return {
        "branches_rejected": [b["name"] for b in targets],
        "runs_rejected": rejected_runs,
        "shared_runs_preserved": [r["id"] for r in current["shared_runs_preserved"]],
        "files_deleted": 0,
        "note": "逻辑剪枝完成；文件仍保留在磁盘，可按需另行归档",
    }
