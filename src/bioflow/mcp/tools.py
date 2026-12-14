"""MCP tool implementations.

Every tool funnels into the same service functions the CLI uses. The project
root is fixed when the process starts: no tool accepts a path, so an agent can
never pivot to another project.

Permission classes (TDD 11.2):
    R read-only, W non-destructive registration, C controlled change
``C`` tools require a one-time token minted by ``bioflow plan approve``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from ..core.errors import BioFlowError, NotFoundError, UsageError
from ..core.models import (
    ApprovalSpec,
    ArtifactSpec,
    CheckpointSpec,
    ExternalJobObservationSpec,
    FinishSpec,
    HandoffFinish,
    HandoffStart,
    ReviewStatus,
    RunSpec,
)
from ..runtime import Session
from ..services import approvals as approvals_service
from ..services import artifacts as artifacts_service
from ..services import branches as branches_service
from ..services import checkpoints as checkpoints_service
from ..services import context as context_service
from ..services import discovery, handoff, overview, workspace
from ..services import external_jobs as external_jobs_service
from ..services import nodes as nodes_service
from ..services import plans as plans_service
from ..services import project as project_service
from ..services import validators as validators_service

WRITES_ENABLED = os.environ.get("BIOFLOW_MCP_READONLY", "0") != "1"
APPROVAL_SPEC_ADAPTER = TypeAdapter(ApprovalSpec)


class ToolError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _session(root: Path) -> Session:
    return Session.open(project=str(root), interface="mcp")


def _call(root: Path, fn, *, read_only: bool = False) -> dict[str, Any]:
    session = None
    try:
        session = Session.open(project=root, interface="mcp", read_only=True) if read_only else _session(root)
        data = fn(session)
        return {
            "ok": True,
            "project_id": session.project_id,
            "revision": session.revision,
            "data": data,
            "warnings": data.get("warnings", []) if isinstance(data, dict) else [],
        }
    except BioFlowError as exc:
        return {"ok": False, "error": exc.to_dict()}
    except ValidationError as exc:
        return {
            "ok": False,
            "error": {
                "code": "validation_failed",
                "message": "工具参数未通过校验",
                "details": {"errors": exc.errors(include_url=False)},
                "recovery_hint": "请按工具 schema 修正参数；未知字段会被拒绝",
            },
        }
    except ToolError as exc:
        return {
            "ok": False,
            "error": {"code": exc.code, "message": exc.message, "details": exc.details},
        }
    except Exception as exc:  # noqa: BLE001 - never crash the MCP transport
        return {
            "ok": False,
            "error": {"code": "internal_error", "message": str(exc), "details": {}},
        }
    finally:
        if session is not None:
            session.close()


def _write_guard() -> None:
    if not WRITES_ENABLED:
        raise ToolError(
            "writes_disabled",
            "MCP 写入被禁用（BIOFLOW_MCP_READONLY=1）；请使用 CLI 登记",
        )


# --------------------------------------------------------------------------- #
# R tools
# --------------------------------------------------------------------------- #
def scan_project(
    root: Path, modules: list[str] | None = None, section: str = "modules",
    offset: int = 0, limit: int = 20,
) -> dict[str, Any]:
    return _call(
        root,
        lambda session: discovery.page(session, modules, section, offset, limit),
        read_only=True,
    )


def get_project_health(
    root: Path,
    severity: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict[str, Any]:
    return _call(
        root,
        lambda s: overview.health_report(s, severity=severity, offset=offset, limit=limit),
        read_only=True,
    )


def get_handoff(
    root: Path,
    session_key: str | None = None,
    checkpoint_id: str | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    return _call(
        root,
        lambda s: handoff.brief(
            s, session_key=session_key, checkpoint_id=checkpoint_id, limit=limit
        ),
        read_only=True,
    )


def get_dashboard(root: Path) -> dict[str, Any]:
    return _call(root, lambda s: overview.dashboard(s, summary=True), read_only=True)


def get_file_impact(
    root: Path,
    path: str | None = None,
    section: str = "runs",
    offset: int = 0,
    limit: int = 20,
) -> dict[str, Any]:
    return _call(
        root,
        lambda s: overview.impact_page(s, path=path, section=section, offset=offset, limit=limit),
        read_only=True,
    )


def get_project_status(root: Path, module_id: str | None = None) -> dict[str, Any]:
    def action(session: Session):
        mid = module_id
        if module_id:
            mid = session.repo.module(module_id)["id"]
        return project_service.project_status(session, module_id=mid)

    return _call(root, action)


def get_project_policy(root: Path, module_id: str | None = None) -> dict[str, Any]:
    def action(session: Session):
        module = session.repo.module(module_id) if module_id else None
        policy = session.bundle.applicable_to(module)
        return {
            "sources": session.bundle.sources,
            "policy": policy.model_dump(),
            "protected_paths": session.protected_paths(module),
            "note": "规则未启用时不会被强制执行",
        }

    return _call(root, action)


def get_context(
    root: Path,
    query: str | None = None,
    module_id: str | None = None,
    branch_id: str | None = None,
    include_history: bool | None = None,
    max_chars: int | None = None,
    review_status: ReviewStatus | None = None,
    session_key: str | None = None,
    detail: str = "full",
    top_k: int | None = None,
    cursor: str | None = None,
    since: str | None = None,
) -> dict[str, Any]:
    def action(session: Session):
        return context_service.get_context(
            cursor=cursor,
            since=since,
            detail=detail,
            top_k=top_k,
            session=session,
            query=query,
            module_id=module_id,
            branch_id=branch_id,
            include_history=include_history,
            max_chars=max_chars,
            review_status=review_status,
            session_key=session_key,
        )

    return _call(root, action, read_only=True)


def get_checkpoint(
    root: Path,
    checkpoint_id: str | None = None,
    session_key: str | None = None,
    module_id: str | None = None,
    branch_id: str | None = None,
) -> dict[str, Any]:
    def action(session: Session):
        if not any((checkpoint_id, session_key, module_id, branch_id)):
            raise UsageError("请指定检查点 ID、会话键、模块或分支")
        checkpoint = checkpoints_service.show_checkpoint(
            session, checkpoint_id=checkpoint_id, session_key=session_key,
            module_id=module_id, branch_id=branch_id,
        )
        if checkpoint is None:
            raise NotFoundError("指定范围内没有检查点")
        return checkpoint

    return _call(root, action)


def resume_session(
    root: Path, session_key: str, *, module_id: str | None = None, branch_id: str | None = None,
    detail: str = "full", max_chars: int | None = None, since: str | None = None, compare_session: str | None = None,
) -> dict[str, Any]:
    def action(session: Session):
        handoff = checkpoints_service.resume_session(
            session, session_key=session_key, module_id=module_id, branch_id=branch_id,
            detail=detail, max_chars=max_chars, since=since, compare_session=compare_session,
        )
        if handoff is None:
            raise NotFoundError("指定会话键没有检查点")
        return handoff

    return _call(root, action, read_only=True)


def get_analysis_graph(
    root: Path,
    module_id: str | None = None,
    branch_id: str | None = None,
    run_id: str | None = None,
    depth: int | None = None,
) -> dict[str, Any]:
    def action(session: Session):
        return nodes_service.graph_view(
            session, module_id=module_id, branch_id=branch_id, run_id=run_id, depth=depth
        )

    return _call(root, action)


def inspect_node(root: Path, run_id: str) -> dict[str, Any]:
    def action(session: Session):
        run = nodes_service.resolve_run(session, run_id)
        return nodes_service.inspect_run(session, run["id"])

    return _call(root, action, read_only=True)


def find_nodes(
    root: Path, query: str | None = None, module: str | None = None, limit: int = 20
) -> dict[str, Any]:
    return _call(root, lambda session: nodes_service.find_nodes(
        session, query=query, module=module, limit=limit,
    ))


def open_project(
    root: Path,
    *,
    module: str | None = None,
    branch: str | None = None,
    query: str | None = None,
    document: str | None = None,
    offset: int = 0,
    branch_offset: int = 0,
    detail: str = "compact",
) -> dict[str, Any]:
    return _call(
        root,
        lambda s: workspace.open_project(
            s,
            module=module,
            branch=branch,
            query=query,
            document=document,
            offset=offset,
            branch_offset=branch_offset,
            detail=detail,
        ),
        read_only=True,
    )


def create_branch(root: Path, name: str, tips: list[str], module_id: str | None = None) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        return branches_service.create_branch(session, name=name, tips=tips, module_id=module_id)

    return _call(root, action)


def compare_branches(root: Path, branches: list[str]) -> dict[str, Any]:
    return _call(root, lambda session: branches_service.compare_branches(session, branches))


def get_plan_approval(root: Path, plan_id: str) -> dict[str, Any]:
    return _call(root, lambda session: approvals_service.describe_approval(session, plan_id))


def list_external_jobs(
    root: Path, run_id: str | None = None, scheduler: str | None = None,
    job_id: str | None = None, limit: int = 20,
) -> dict[str, Any]:
    return _call(root, lambda session: external_jobs_service.list_external_jobs(
        session, run_ref=run_id, scheduler=scheduler, job_id=job_id, limit=limit,
    ))


def list_artifacts(
    root: Path,
    run_id: str | None = None,
    branch_id: str | None = None,
    valid_only: bool = True,
) -> dict[str, Any]:
    def action(session: Session):
        rid = nodes_service.resolve_run(session, run_id)["id"] if run_id else None
        return {
            "artifacts": artifacts_service.artifact_entries(
                session, run_id=rid, branch_id=branch_id, valid_only=valid_only
            )
        }

    return _call(root, action)


def validate_outputs(
    root: Path, module_id: str | None = None, run_id: str | None = None
) -> dict[str, Any]:
    def action(session: Session):
        rid = nodes_service.resolve_run(session, run_id)["id"] if run_id else None
        return validators_service.validate_outputs(session, module_id=module_id, run_id=rid)

    return _call(root, action)


def preview_invalidation(root: Path, run_id: str, reason: str) -> dict[str, Any]:
    def action(session: Session):
        run = nodes_service.resolve_run(session, run_id)
        return nodes_service.preview_invalidation(session, run["id"], reason)

    return _call(root, action)


def preview_prune(root: Path, branch_ids: list[str], keep: list[str] | None = None) -> dict[str, Any]:
    def action(session: Session):
        return branches_service.preview_prune(session, branch_ids, keep=keep)

    return _call(root, action)


def inspect_documents(root: Path) -> dict[str, Any]:
    from ..services import progress

    def action(session: Session):
        return {
            "progress": progress.inspect_progress(session),
            "parameters": progress.inspect_parameters(session),
        }

    return _call(root, action, read_only=True)


def preview_parameters(
    root: Path, module_id: str, section: str, *, append: bool = False
) -> dict[str, Any]:
    from ..services import progress

    return _call(
        root, lambda s: progress.preview_parameters(s, module_id, section, append=append),
        read_only=True,
    )


def preview_progress(root: Path, module_id: str, summary_line: str | None = None,
                     section_lines: list[str] | None = None, *, append: bool = False) -> dict[str, Any]:
    from ..core.models import ProgressUpdateSpec
    from ..services import progress as progress_service

    def action(session: Session):
        spec = ProgressUpdateSpec(
            module_id=module_id,
            summary_line=summary_line,
            section_lines=section_lines or [],
            append=append,
        )
        preview = progress_service.preview_progress(session, spec)
        preview.pop("new_text", None)
        return preview

    return _call(root, action, read_only=True)


# --------------------------------------------------------------------------- #
# W tools
# --------------------------------------------------------------------------- #
def record_job_observation(
    root: Path, run_id: str, observation: ExternalJobObservationSpec | dict[str, Any]
) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        spec = ExternalJobObservationSpec.model_validate(observation)
        return external_jobs_service.record_job_observation(session, run_id, spec)

    return _call(root, action)


def prepare_approval(root: Path, request: ApprovalSpec | dict[str, Any]) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        spec = APPROVAL_SPEC_ADAPTER.validate_python(request)
        return approvals_service.prepare_approval(session, spec)

    return _call(root, action)


def register_analysis(root: Path, node_id: str, run_spec: RunSpec | dict[str, Any]) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        spec = RunSpec.model_validate(run_spec)
        node = session.repo.node(node_id)
        return nodes_service.register_run(session, node["id"], spec)

    return _call(root, action)


def finish_analysis(
    root: Path, run_id: str, finish_spec: FinishSpec | dict[str, Any], *, detail: str = "full"
) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        spec = FinishSpec.model_validate(finish_spec)
        run = nodes_service.resolve_run(session, run_id)
        result = nodes_service.finish_run(session, run["id"], spec)
        return _run_receipt(result) if detail == "compact" else result

    return _call(root, action)


def _run_receipt(result: dict[str, Any]) -> dict[str, Any]:
    finished = result["run"]
    result["run"] = {
        **{key: finished[key] for key in (
            "id", "execution_status", "validity", "validation_status", "review_status", "params",
        )},
        "exit_code": finished["evidence"].get("exit_code"),
    }
    if "outputs" in result:
        result["outputs"] = [
            {key: artifact[key] for key in ("id", "relpath", "storage_status")}
            for artifact in result["outputs"]
        ]
    return result


def start_handoff(root: Path, node_id: str, spec: HandoffStart | dict[str, Any]) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        return _run_receipt(nodes_service.start_handoff(session, node_id, HandoffStart.model_validate(spec)))

    return _call(root, action)


def finish_handoff(root: Path, run_id: str, spec: HandoffFinish | dict[str, Any]) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        return _run_receipt(nodes_service.finish_handoff(session, run_id, HandoffFinish.model_validate(spec)))

    return _call(root, action)


def handoff_context(root: Path, query: str, target_node: str | None, target_module: str | None) -> dict[str, Any]:
    def action(session: Session):
        result = context_service.get_context(session, query=query, include_history=False, compact=True)
        if target_node or target_module:
            result["targets"] = nodes_service.find_nodes(session, query=target_node, module=target_module)
        return result

    return _call(root, action)


def register_artifact(
    root: Path, artifact_spec: dict[str, Any], run_id: str | None = None
) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        spec = ArtifactSpec.model_validate(artifact_spec)
        if run_id:
            spec.producing_run_id = nodes_service.resolve_run(session, run_id)["id"]
        return artifacts_service.register_artifact(session, spec)

    return _call(root, action)


def save_checkpoint(
    root: Path, checkpoint_spec: CheckpointSpec | dict[str, Any], *, detail: str = "full", context_token: str | None = None, memory_token: str | None = None
) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        spec = CheckpointSpec.model_validate(checkpoint_spec)
        checkpoint = checkpoints_service.save_checkpoint(session, spec, context_token=context_token, memory_token=memory_token)
        if detail == "compact":
            task = checkpoint["task"]
            return {
                "id": checkpoint["id"],
                "session_key": checkpoint["session_key"],
                "task": {key: task[key] for key in ("task", "run_ids", "artifact_ids", "context_token", "memory_token") if key in task},
            }
        return checkpoint

    return _call(root, action)


# --------------------------------------------------------------------------- #
# C tools (token required)
# --------------------------------------------------------------------------- #
def invalidate_node(root: Path, approved_plan_token: str) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        plan = plans_service.resolve_token(session, approved_plan_token)
        if plan["kind"] != "invalidate":
            raise ToolError("scope_mismatch", "令牌不属于失效计划")
        return plans_service.apply_plan(
            session, plan["id"], digest=plan["digest"], token=approved_plan_token
        )

    return _call(root, action)


def accept_branch(root: Path, approved_plan_token: str) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        plan = plans_service.resolve_token(session, approved_plan_token)
        if plan["kind"] != "accept":
            raise ToolError("scope_mismatch", "令牌不属于分支接受计划")
        return plans_service.apply_plan(
            session, plan["id"], digest=plan["digest"], token=approved_plan_token
        )

    return _call(root, action)


def prune_branch(root: Path, approved_plan_token: str) -> dict[str, Any]:
    def action(session: Session):
        _write_guard()
        plan = plans_service.resolve_token(session, approved_plan_token)
        if plan["kind"] != "prune":
            raise ToolError("scope_mismatch", "令牌不属于剪枝计划")
        return plans_service.apply_plan(
            session, plan["id"], digest=plan["digest"], token=approved_plan_token
        )

    return _call(root, action)
