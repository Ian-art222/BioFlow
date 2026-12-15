"""Exploratory branches: closure, comparison, acceptance and selective pruning.

Two rules drive everything here:

* accepting a branch **never** prunes its siblings;
* pruning never deletes files and never breaks a kept branch - if it would, the
  operation is refused with a conflict report.
"""

from __future__ import annotations

from typing import Any

from ..core import comparison
from ..core.errors import ConflictError, SafetyError, UsageError
from ..core.ids import now_iso
from ..core.models import BranchStatus
from ..runtime import Session
from ..storage.repositories import Repository
from .eligibility import assess_runs
from .reachability import closure as run_closure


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
    return run_closure(repo, set(tips), upstream=True)


def resolve_branch(session: Session, ref: str) -> dict[str, Any]:
    repo = session.repo
    return repo.branch_by_name(ref) or repo.branch(ref)


def live_blockers(session, branch, ids, checks=None):
    checks = assess_runs(session, ids) if checks is None else checks
    blocked = []
    if not ids or branch["status"] in {"rejected", "pruned"}:
        blocked.append({"run_id": None, "reasons": ["branch_unavailable"]})
    for rid in sorted(ids):
        state = checks.get(rid)
        if not state or not state["reusable"]:
            blocked.append({"run_id": rid, "reasons": state["reasons"]["reusable"] if state else ["unknown"]})
    return blocked


def list_branches(session: Session) -> list[dict[str, Any]]:
    repo = session.repo
    states = repo.branch_tip_states()
    result = []
    for branch in repo.branches():
        bid = branch["id"]
        tips = [dict(row, id=row["run_id"]) for row in states.get(bid, [])]
        scope = run_closure(repo, {row["id"] for row in tips}, upstream=True)
        result.append({
            "name": branch["name"], "status": branch["status"], "tips": len(tips),
            "closure_size": len(scope), "usable": not live_blockers(session, branch, {r["id"] for r in tips}),
            "id": bid,
        })
    return result


def branch_detail(session: Session, ref: str) -> dict[str, Any]:
    repo = session.repo
    branch = resolve_branch(session, ref)
    tips = repo.tips(branch["id"])
    closure = run_closure(repo, set(tips), upstream=True)
    runs = repo.runs(ids=sorted(closure))
    refs = repo.refs_for_runs(closure)
    names = {r["node_id"]: r["node"] for r in repo.graph_nodes(ids=closure)}
    return _detail(session, branch, set(tips), runs, refs, names)


def _detail(session, branch, tips, runs, refs, node_names):
    tip_runs = [r for r in runs if r["id"] in tips]
    blockers = live_blockers(session, branch, {r["id"] for r in tip_runs})
    artifacts = [a for r in runs for a in refs.get(r["id"], ())]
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
        "closure_size": len(runs),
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
    selected = [resolve_branch(session, ref) for ref in refs]
    tips = repo.branch_tips({b["id"] for b in selected})
    scopes = {bid: run_closure(repo, set(ids), upstream=True) for bid, ids in tips.items()}
    all_ids = set().union(*scopes.values())
    runs = {r["id"]: r for r in repo.runs(ids=sorted(all_ids))}
    node_names = {r["node_id"]: r["node"] for r in repo.graph_nodes(ids=all_ids)}
    files = repo.refs_for_runs(all_ids)
    parents = {rid: set() for rid in all_ids}
    for parent, child in repo.adjacent_edges(all_ids, upstream=True):
        parents[child].add(parent)
    entries = []
    for branch in selected:
        bid = branch["id"]
        subset = [runs[rid] for rid in sorted(scopes[bid]) if rid in runs]
        detail = _detail(session, branch, set(tips[bid]), subset, files, node_names)
        rows = []
        for run in subset:
            artifacts = files.get(run["id"], ())
            rows.append(
                {
                    "run_id": run["id"],
                    "node": node_names.get(run["node_id"]),
                    "version": run["version"],
                    "method": run["method"],
                    "params": run["params"],
                    "upstream_run_ids": sorted(parents[run["id"]]),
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
    comparisons = []
    checks = assess_runs(session, {rid for group in tips.values() for rid in group})
    for other in selected[1:]:
        pair = (selected[0], other)
        ids = [b["id"] for b in pair]
        result = {"branches": ids, "comparable": False}
        if any(len(tips[bid]) != 1 for bid in ids):
            result["reasons"] = ["ambiguous_tips"]
        elif any(b["status"] == "rejected" for b in pair):
            result["reasons"] = ["branch_rejected"]
        else:
            keys = [next(iter(tips[bid])) for bid in ids]
            result["runs"] = keys
            if not all(checks.get(rid, {}).get("reusable") for rid in keys):
                result["reasons"] = ["run_needs_review"]
            else:
                result.update(comparison.compare(*(runs[rid]["evidence"].get("comparison") for rid in keys)))
        comparisons.append(result)
    return {
        "comparisons": comparisons,
        "branches": entries,
        "shared_run_ids": sorted(set.intersection(*(
            {run["run_id"] for run in entry["runs"]} for entry in entries
        ))),
        "note": "比较只呈现登记事实；方法优劣与取舍由研究者判断",
    }


def prepare_accept(session: Session, ref: str) -> dict[str, Any]:
    from .plans import prepare_plan

    revision = session.revision
    branch = resolve_branch(session, ref)
    detail = branch_detail(session, branch["name"])
    if detail["accept_blockers"]:
        raise ConflictError(
            "分支末端尚未满足接受条件",
            details={"branch": branch["name"], "blockers": detail["accept_blockers"]},
            recovery_hint="请核对末端与上游资格、文件及审阅状态",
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
    branch = resolve_branch(session, ref)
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
    blockers = live_blockers(session, branch, set(tips))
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


def partition_branches(repo: Repository, target_ids: set[str]):
    """All other tips protect their entire upstream closure, including shared tips."""
    all_branches = repo.branches()
    keep_branches = [b for b in all_branches if b["id"] not in target_ids]
    tips = repo.branch_tips({b["id"] for b in all_branches})
    target_closure = run_closure(repo, {rid for bid in target_ids for rid in tips[bid]}, upstream=True)
    keep_closure = run_closure(
        repo, {rid for b in keep_branches for rid in tips[b["id"]]} | repo.decision_references(), upstream=True
    )
    return keep_branches, tips, target_closure, keep_closure


def preview_prune(
    session: Session,
    refs: list[str],
    *,
    keep: list[str] | None = None,
) -> dict[str, Any]:
    if not refs:
        raise UsageError("请至少指定一个待剪枝分支")
    repo = session.repo
    targets = [resolve_branch(session, r) for r in refs]
    target_ids = {b["id"] for b in targets}
    accepted = [b for b in targets if b["status"] == BranchStatus.ACCEPTED.value]
    if accepted:
        raise SafetyError(
            "不能剪枝已接受的分支",
            details={"branches": [b["name"] for b in accepted]},
            recovery_hint="如确需放弃，请由用户先显式改变该分支状态",
        )
    requested_keep = [resolve_branch(session, ref) for ref in keep or []]
    overlap = [b for b in requested_keep if b["id"] in target_ids]
    if overlap:
        raise UsageError(
            "同一分支不能既剪枝又保留",
            details={"branches": [b["name"] for b in overlap]},
        )
    keep_branches, tips, target_closure, keep_closure = partition_branches(repo, target_ids)
    shared = target_closure & keep_closure
    exclusive = target_closure - keep_closure
    orphan_dependents = run_closure(repo, exclusive, upstream=False) - target_closure
    runs = {r["run_id"]: r for r in repo.graph_nodes(ids=target_closure | orphan_dependents)}
    conflicts: list[dict[str, Any]] = []

    # a target tip that is required by a kept branch would break that branch
    for branch in targets:
        for tip in tips[branch["id"]]:
            if tip in keep_closure and tip not in (target_closure - keep_closure):
                conflicts.append(
                    {
                        "type": "kept_branch_depends_on_target_tip",
                        "branch": branch["name"],
                        "run_id": tip,
                        "message": "保留分支、采纳决策或陈述证据依赖该末端，禁止剪枝",
                    }
                )

    # dependents outside the target closure that rely on exclusive runs
    for run_id in sorted(orphan_dependents):
        run = runs.get(run_id)
        if run is None:
            continue
        conflicts.append(
            {
                "type": "unowned_dependent",
                "run_id": run_id,
                "node": run["node"],
                "module_id": run["module_id"],
                "message": "该运行不在待剪枝分支闭包中却依赖待废弃节点，需要用户决定处理范围",
            }
        )

    outputs = {
        a["id"]: a for group in repo.refs_for_runs(exclusive).values()
        for a in group if a["ref_role"] == "output"
    }
    outside = repo.externally_referenced(set(outputs), exclusive)
    exclusive_artifacts = {key: a for key, a in outputs.items() if key not in outside}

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
                "node": runs[rid]["node"],
                "version": runs[rid]["version"],
                "validity": runs[rid]["validity"],
                "review_status": runs[rid]["review_status"],
            }
            for rid in sorted(exclusive)
        ],
        "shared_runs_preserved": [
            {
                "id": rid,
                "node": runs[rid]["node"],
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
