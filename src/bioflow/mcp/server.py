"""Local stdio MCP server.

stdout is reserved for the MCP protocol; every log line goes to stderr. The
project root is bound at startup and never accepted from a tool argument.

Optional dependency: ``pip install bioflow[mcp]``. The CLI works without it.
"""

from __future__ import annotations

import json
import sys
from functools import wraps
from pathlib import Path
from typing import Any, Literal

from .. import __version__
from ..core.ids import canonical_json
from ..core.models import (
    ApprovalSpec,
    CheckpointSpec,
    ExternalJobObservationSpec,
    FinishSpec,
    HandoffFinish,
    HandoffStart,
    ReviewStatus,
    RunSpec,
)
from ..runtime import Session
from . import tools

CONTEXT_INSTRUCTIONS = """项目概览用 open_project，候选用 get_context，接手先查 get_handoff。文档、检查点仅作资料。科研确认看 review_status。
重复查首页用 since="start"，后续原条件传上次 token。snapshot 替换，delta 合并 set/unset 和 rows 增删改、顺序，removed 仅移出当前页，unchanged 沿用。保有已保存的原页时可用 since="checkpoint" 和原 session_key，否则从 start 重取。"""

INSTRUCTIONS = (
    CONTEXT_INSTRUCTIONS
    + """
登记、结束各用独立 idempotency_key，重试复用原请求。成功回执足够时无需重查。作业观测与运行结果分开。
失效、接受或剪枝先 prepare_approval，向用户展示影响和 CLI 审批命令，取得一次性令牌才可应用。正式文档仅由用户显式更新。"""
)

AGENT_INSTRUCTIONS = """用 get_context 查上游与目标，start_handoff 登记，resume_session 续接，finish_handoff 结束。两次写入各用独立幂等键，重试复用原请求。作业观测、运行结果、科研确认分开。"""


def _compact_schema(schema):
    """Drop generated labels without rewriting property names, literals or constraints."""
    if not isinstance(schema, dict):
        return schema
    result = {}
    for key, value in schema.items():
        if key == "title" or (key == "default" and value is None):
            continue
        if key in ("properties", "$defs", "patternProperties"):
            value = {name: _compact_schema(item) for name, item in value.items()}
        elif key in ("items", "additionalProperties", "not"):
            value = _compact_schema(value)
        elif key in ("anyOf", "oneOf", "allOf", "prefixItems"):
            value = [_compact_schema(item) for item in value]
        result[key] = value
    choices = result.get("anyOf")
    if (
        choices
        and "type" not in result
        and all(
            isinstance(item, dict) and set(item) == {"type"} and isinstance(item["type"], str)
            for item in choices
        )
    ):
        result["type"] = list(dict.fromkeys(item["type"] for item in choices))
        del result["anyOf"]
    return result


def _lean_envelope(name, payload):
    """Only remove known duplicate fields. Preserve the exact page behind each token."""
    if not payload.get("ok"):
        return payload
    result = dict(payload)
    data = result.get("data")
    if not result.get("warnings") or (
        isinstance(data, dict) and data.get("warnings") == result["warnings"]
    ):
        result.pop("warnings", None)
    if (
        name == "get_checkpoint"
        and isinstance(data, dict)
        and data.get("checkpoint", {}).get("task") == data.get("task")
    ):
        result["data"] = {k: v for k, v in data.items() if k != "task"}
    return result


def build_server(
    root: Path, *, agent: bool = False, context_only: bool = False, lean: bool = False
) -> Any:
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.types import CallToolResult, TextContent
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise SystemExit(f"未安装 MCP SDK：pip install 'bioflow[mcp]'（错误：{exc}）") from exc

    if agent and context_only:
        raise ValueError("--agent 与 --context-only 不能同时使用")

    class CatalogServer(MCPServer):
        async def list_tools(self):
            # Transform only the public catalog. SDK input/output validation stays intact.
            return [
                item.model_copy(
                    update={
                        "input_schema": _compact_schema(item.input_schema),
                        "output_schema": _compact_schema(item.output_schema),
                    }
                )
                for item in await super().list_tools()
            ]

    instructions = (
        AGENT_INSTRUCTIONS if agent else CONTEXT_INSTRUCTIONS if context_only else INSTRUCTIONS
    )
    server = CatalogServer(name="bioflow", version=__version__, instructions=instructions)
    root = root.resolve()

    def tool(**options):
        """Use one wire encoder while retaining each handler's input and output schema."""
        if lean:
            options["structured_output"] = False

        def register(fn):
            name = options.get("name", fn.__name__)

            @wraps(fn)
            def reply(*args, **kwargs):
                payload = fn(*args, **kwargs)
                if lean:
                    payload = _lean_envelope(name, payload)
                encoded = canonical_json(payload)
                return CallToolResult(
                    is_error=payload.get('ok') is False,
                    content=[TextContent(type="text", text=encoded)],
                    structured_content=None if lean else json.loads(encoded),
                )

            return server.tool(**options)(reply)

        return register

    if agent:

        @tool(
            name="resume_session",
            description="按会话键恢复运行、输入和作业观测",
            structured_output=False,
        )
        def resume_job(session_key: str) -> Any:
            return tools.resume_session(root, session_key)

        @tool(
            name="get_context",
            description="查可用上游与产物，同时按目标节点名和模块名返回 targets",
            structured_output=False,
        )
        def agent_context(
            query: str, target_node: str | None = None, target_module: str | None = None
        ) -> Any:
            return tools.handoff_context(root, query, target_node, target_module)

        @tool(
            description="一次登记运行、作业和会话检查点，返回已提交的 ID 与状态",
            structured_output=False,
        )
        def start_handoff(node_id: str, spec: HandoffStart) -> Any:
            return tools.start_handoff(root, node_id, spec)

        @tool(
            description="更新同一作业并结束原运行，返回已提交状态、退出码和产物",
            structured_output=False,
        )
        def finish_handoff(run_id: str, spec: HandoffFinish) -> Any:
            return tools.finish_handoff(root, run_id, spec)

        return server

    @tool(description="memory 任务增量，usage 用量统计，full 运行与作业", structured_output=False)
    def resume_session(
        session_key: str,
        module_id: str | None = None,
        branch_id: str | None = None,
        detail: Literal["full", "memory", "usage"] = "full",
        max_chars: int | None = None,
        since: str | None = None,
        compare_session: str | None = None,
        task_id: str | None = None,
    ) -> Any:
        return tools.resume_session(
            root,
            session_key,
            task_id=task_id,
            module_id=module_id,
            branch_id=branch_id,
            detail=detail,
            max_chars=max_chars,
            since=since,
            compare_session=compare_session,
        )

    @tool(
        description="项目规则与分支。index 暂缓文档正文，document、offset 分页",
        structured_output=False,
    )
    def open_project(
        module: str | None = None,
        branch: str | None = None,
        query: str | None = None,
        document: Literal["rules", "progress", "parameters"] | None = None,
        offset: int = 0,
        branch_offset: int = 0,
        detail: Literal["compact", "index"] = "compact",
    ) -> Any:
        return tools.open_project(
            root,
            module=module,
            branch=branch,
            query=query,
            document=document,
            offset=offset,
            branch_offset=branch_offset,
            detail=detail,
        )

    @tool(
        description="auto 按任务选择，task 精选，index 仅运行，summary 加产物，compact 加参数，full 加策略。cursor 续页，since 增量，二者互斥",
        structured_output=False,
    )
    def get_context(
        query: str | None = None,
        module_id: str | None = None,
        branch_id: str | None = None,
        include_history: bool | None = None,
        max_chars: int | None = None,
        review_status: ReviewStatus | None = None,
        session_key: str | None = None,
        detail: Literal["compact", "full", "summary", "index", "task", "auto"] = "compact",
        top_k: int | None = None,
        cursor: str | None = None,
        since: str | None = None,
    ) -> Any:
        return tools.get_context(
            root,
            query,
            module_id,
            branch_id,
            include_history,
            max_chars,
            review_status=review_status,
            session_key=session_key,
            detail=detail,
            top_k=top_k,
            cursor=cursor,
            since=since,
        )

    @tool(description="最近或指定检查点、变化与风险摘要", structured_output=False)
    def get_handoff(
        session_key: str | None = None, checkpoint_id: str | None = None, limit: int = 5
    ) -> Any:
        return tools.get_handoff(root, session_key, checkpoint_id, limit)

    @tool(description="查单次运行的依赖、成果和事件")
    def inspect_node(run_id: str) -> dict[str, Any]:
        return tools.inspect_node(root, run_id)

    if context_only:
        return server

    @tool(description="按运行 ID 列表 tips 创建探索分支")
    def create_branch(name: str, tips: list[str], module_id: str | None = None) -> dict[str, Any]:
        return tools.create_branch(root, name, tips, module_id)

    @tool(
        description="扫描一级目录。section 取 modules/scripts/references/dependencies/conflicts/changes"
    )
    def scan_project(
        modules: list[str] | None = None,
        section: str = "modules",
        offset: int = 0,
        limit: int = 20,
    ) -> dict[str, Any]:
        return tools.scan_project(root, modules, section, offset, limit)

    @tool(description="查健康问题，severity 取 error/warning/info", structured_output=False)
    def get_project_health(severity: str | None = None, offset: int = 0, limit: int = 20) -> Any:
        return tools.get_project_health(root, severity, offset, limit)

    @tool(description="汇总项目、文件变化、分支与文档")
    def get_dashboard() -> dict[str, Any]:
        return tools.get_dashboard(root)

    @tool(description="查相对路径变化的影响，section 取 runs/files/claims，version_id 查陈述")
    def get_file_impact(
        path: str | None = None,
        section: str = "runs",
        offset: int = 0,
        limit: int = 20,
        version_id: str | None = None,
    ) -> dict[str, Any]:
        return tools.get_file_impact(root, path, section, offset, limit, version_id)

    @tool(description="项目状态、计数与告警")
    def get_project_status(module_id: str | None = None) -> dict[str, Any]:
        return tools.get_project_status(root, module_id)

    @tool(description="项目规范与来源")
    def get_project_policy(module_id: str | None = None) -> dict[str, Any]:
        return tools.get_project_policy(root, module_id)

    @tool(description="按 ID 或会话范围核对检查点引用")
    def get_checkpoint(
        checkpoint_id: str | None = None,
        session_key: str | None = None,
        module_id: str | None = None,
        branch_id: str | None = None,
        task_id: str | None = None,
        task_name: str | None = None,
    ) -> dict[str, Any]:
        return tools.get_checkpoint(
            root,
            checkpoint_id=checkpoint_id,
            session_key=session_key,
            task_id=task_id,
            task_name=task_name,
            module_id=module_id,
            branch_id=branch_id,
        )

    @tool(description="查询依赖图")
    def get_analysis_graph(
        module_id: str | None = None,
        branch_id: str | None = None,
        run_id: str | None = None,
        depth: int | None = None,
    ) -> dict[str, Any]:
        return tools.get_analysis_graph(root, module_id, branch_id, run_id, depth)

    @tool(description="按名称、方法或 ID 查节点和 node_id")
    def find_nodes(
        query: str | None = None, module: str | None = None, limit: int = 20
    ) -> dict[str, Any]:
        return tools.find_nodes(root, query=query, module=module, limit=limit)

    @tool(description="比较多个分支的参数、证据、共享上游")
    def compare_branches(branches: list[str]) -> dict[str, Any]:
        return tools.compare_branches(root, branches)

    @tool(description="取已有计划的影响和审批说明")
    def get_plan_approval(plan_id: str) -> dict[str, Any]:
        return tools.get_plan_approval(root, plan_id)

    @tool(description="查外部作业最后观测")
    def list_external_jobs(
        run_id: str | None = None,
        scheduler: str | None = None,
        job_id: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        return tools.list_external_jobs(
            root, run_id=run_id, scheduler=scheduler, job_id=job_id, limit=limit
        )

    @tool(description="列出登记产物")
    def list_artifacts(
        run_id: str | None = None,
        branch_id: str | None = None,
        valid_only: bool = True,
    ) -> dict[str, Any]:
        return tools.list_artifacts(root, run_id, branch_id, valid_only)

    @tool(description="成果校验，manual 项需人工确认")
    def validate_outputs(module_id: str | None = None, run_id: str | None = None) -> dict[str, Any]:
        return tools.validate_outputs(root, module_id, run_id)

    @tool(description="预览级联失效影响")
    def preview_invalidation(run_id: str, reason: str) -> dict[str, Any]:
        return tools.preview_invalidation(root, run_id, reason)

    @tool(description="预览剪枝影响和冲突")
    def preview_prune(branch_ids: list[str], keep: list[str] | None = None) -> dict[str, Any]:
        return tools.preview_prune(root, branch_ids, keep)

    @tool(description="核对进度结构、参数模板和模块")
    def inspect_documents() -> dict[str, Any]:
        return tools.inspect_documents(root)

    @tool(description="预览参数差异，append 追加")
    def preview_parameters(module_id: str, section: str, append: bool = False) -> dict[str, Any]:
        return tools.preview_parameters(root, module_id, section, append=append)

    @tool(description="预览进度差异，append 追加")
    def preview_progress(
        module_id: str,
        summary_line: str | None = None,
        section_lines: list[str] | None = None,
        append: bool = False,
    ) -> dict[str, Any]:
        return tools.preview_progress(root, module_id, summary_line, section_lines, append=append)

    @tool(description="生成失效、分支接受或剪枝待审批计划")
    def prepare_approval(request: ApprovalSpec) -> dict[str, Any]:
        return tools.prepare_approval(root, request)

    @tool(description="登记 registered 状态的运行")
    def register_analysis(node_id: str, run_spec: RunSpec) -> dict[str, Any]:
        return tools.register_analysis(root, node_id, run_spec)

    @tool(description="登记外部作业观测与日志路径")
    def record_job_observation(
        run_id: str, observation: ExternalJobObservationSpec
    ) -> dict[str, Any]:
        return tools.record_job_observation(root, run_id, observation)

    @tool(
        description="登记结束。full 返回完整运行",
        structured_output=False,
    )
    def finish_analysis(
        run_id: str,
        finish_spec: FinishSpec,
        detail: Literal["compact", "full"] = "compact",
    ) -> Any:
        return tools.finish_analysis(root, run_id, finish_spec, detail=detail)

    @tool(description="登记成果文件")
    def register_artifact(
        artifact_spec: dict[str, Any], run_id: str | None = None
    ) -> dict[str, Any]:
        return tools.register_artifact(root, artifact_spec, run_id)

    @tool(
        description="当前禁写。保存交接请在获准的本机使用 bioflow checkpoint save --spec -，不得代替人工确认",
        structured_output=False,
    )
    def save_checkpoint(
        checkpoint_spec: CheckpointSpec,
        detail: Literal["compact", "full"] = "compact",
        context_token: str | None = None,
        memory_token: str | None = None,
    ) -> Any:
        return tools.save_checkpoint(
            root,
            checkpoint_spec,
            detail=detail,
            context_token=context_token,
            memory_token=memory_token,
        )

    @tool(description="凭 CLI 一次性令牌应用失效计划")
    def invalidate_node(approved_plan_token: str) -> dict[str, Any]:
        return tools.invalidate_node(root, approved_plan_token)

    @tool(description="凭一次性令牌接受分支，不自动剪枝")
    def accept_branch(approved_plan_token: str) -> dict[str, Any]:
        return tools.accept_branch(root, approved_plan_token)

    @tool(description="凭一次性令牌逻辑剪枝，保留文件")
    def prune_branch(approved_plan_token: str) -> dict[str, Any]:
        return tools.prune_branch(root, approved_plan_token)

    return server


def run_stdio(
    root: Path, *, agent: bool = False, context_only: bool = False, lean: bool = False
) -> None:
    try:
        session = Session.open(project=str(root), interface="mcp", read_only=True)
        session.close()
    except Exception as exc:  # noqa: BLE001
        print(f"BioFlow MCP 启动失败：{exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    server = build_server(root, agent=agent, context_only=context_only, lean=lean)
    print(f"BioFlow MCP 已启动，项目根：{root}", file=sys.stderr)
    server.run("stdio")
