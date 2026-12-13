"""Prepare controlled operations and describe the plan for human review."""

from __future__ import annotations

from typing import Any

from ..core.errors import SafetyError
from ..core.models import AcceptApprovalSpec, ApprovalSpec, InvalidateApprovalSpec
from ..runtime import Session
from . import branches, nodes, plans

APPLY_TOOLS = {"invalidate": "invalidate_node", "accept": "accept_branch", "prune": "prune_branch"}
SAMPLE_SIZE = 10


def prepare_approval(session: Session, request: ApprovalSpec) -> dict[str, Any]:
    if isinstance(request, InvalidateApprovalSpec):
        run = nodes.resolve_run(session, request.run_id)
        plan = nodes.invalidate_run(session, run["id"], request.reason)["plan"]
    elif isinstance(request, AcceptApprovalSpec):
        plan = branches.prepare_accept(session, request.branch)["plan"]
    else:
        result = branches.prepare_prune(session, request.branches, keep=request.keep)
        plan = result["plan"]
        if plan is None:
            preview = result["preview"]
            return {
                "kind": "prune",
                "status": "blocked",
                "approvable": False,
                "summary": "当前剪枝范围存在依赖冲突，需调整目标分支或处理冲突。",
                "targets": preview["targets"],
                "conflicts": preview["conflicts"],
                "warnings": preview["warnings"],
            }
    return describe_approval(session, plan["id"])


def describe_approval(session: Session, plan_id: str) -> dict[str, Any]:
    plan = plans.get_plan(session, plan_id)
    kind = plan["kind"]
    if kind not in APPLY_TOOLS:
        raise SafetyError("此计划类型需要在本地 CLI 处理", details={"kind": kind})
    payload = plan["plan"]
    summary, impact = _describe_impact(kind, payload)
    current = session.revision
    blockers = plans.approval_blockers(plan, current)
    command = ["bioflow", "--project", str(session.root), "plan"]
    response = {
        "plan_id": plan["id"],
        "kind": kind,
        "status": plan["status"],
        "approvable": not blockers,
        "project": {"id": session.project_id, "name": session.meta["name"]},
        "base_revision": plan["base_revision"],
        "current_revision": current,
        "digest": plan["digest"],
        "expires_at": plan["expires_at"],
        "summary": summary,
        "impact": impact,
        "notes": payload.get("notes", [payload["note"]] if "note" in payload else []),
        "warnings": payload.get("warnings", []),
        "blockers": blockers,
        "review_argv": [*command, "show", plan_id],
    }
    if not blockers:
        response.update(
            approve_argv=[*command, "approve", plan_id],
            apply_tool=APPLY_TOOLS[kind],
            approval_instructions=(
                "将计划说明和审阅命令交给用户。"
                "用户核对后在本地运行批准命令，可以把签发的一次性令牌交给 Agent 继续应用。"
            ),
        )
    return response


def _describe_impact(kind: str, payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if kind == "invalidate":
        root = payload["root_run"]
        affected = payload["affected_runs"]
        return (
            f"将 {root['node']} v{root['version']} 及其依赖后代标记为失效，共 {len(affected)} 个运行。",
            {
                "root_run": root,
                "reason": payload["reason"],
                "runs_to_invalidate": len(affected),
                "affected_run_sample": affected[:SAMPLE_SIZE],
                "referenced_artifacts": len(payload["affected_artifacts"]),
                "files_deleted": 0,
            },
        )
    if kind == "accept":
        return (
            f"将分支 {payload['name']} 标记为已接受。",
            {
                "branch_id": payload["branch_id"],
                "branch": payload["name"],
                "tips": payload["tips"],
                "runs_in_branch": payload["closure_size"],
                "branch_status_after": "accepted",
                "run_review_status_changes": 0,
                "files_deleted": 0,
            },
        )
    targets = payload["targets"]
    rejected = payload["runs_to_reject"]
    return (
        f"对分支 {'、'.join(target['name'] for target in targets)} 执行逻辑剪枝，共拒绝 {len(rejected)} 个独占运行。",
        {
            "targets": targets,
            "kept_branches": payload["keep"],
            "runs_to_reject": len(rejected),
            "affected_run_sample": rejected[:SAMPLE_SIZE],
            "shared_runs_preserved": len(payload["shared_runs_preserved"]),
            "artifacts_kept_on_disk": len(payload["artifacts_kept_on_disk"]),
            "files_deleted": 0,
        },
    )
