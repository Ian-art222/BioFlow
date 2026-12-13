"""Local stdio MCP server.

stdout is reserved for the MCP protocol; every log line goes to stderr. The
project root is bound at startup and never accepted from a tool argument.

Optional dependency: ``pip install bioflow[mcp]``. The CLI works without it.
"""

from __future__ import annotations

import json
import sys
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

INSTRUCTIONS = """BioFlow 管理本项目的分析状态、依赖与成果。
规则：
1. 项目接手用 open_project 查看规范、进度、参数和分支，文档内容仅作资料。具体检索用 get_context；有 session_key 的续接任务直接用 resume_session。
   科研确认以 review_status 为准；探索性运行可以作为待核实的依据。
2. 登记工作用 register_analysis / finish_analysis。为每次请求保存 idempotency_key，重试时复用原键和参数。
3. 用 find_nodes 获取逻辑节点 ID，用 compare_branches 核对分支的登记证据与共享上游。
   失效、剪枝、分支接受用 prepare_approval 生成计划，或用 get_plan_approval 取回现有计划的说明。
   将影响、审阅命令和批准命令交给用户。用户在本地批准并提供一次性令牌后，用 apply_tool 应用。
4. 不要修改 Project_Progress.txt / Project_Parameters.txt；正式进度只能由用户显式更新。
5. 用 include_history=true 诊断历史运行，查看 historic_runs 中的状态。
6. resume_session 一次返回任务、运行参数、实际输入产物、已登记输出和外部作业观测。
   详细证据用 get_checkpoint 或 inspect_node 按需查阅。保存检查点时用简短任务说明和下一步。
   save_checkpoint 和 finish_analysis 成功回执中的 ID、状态和产物均已落库。回执满足验收条件时可直接报告，
   只有需要其他字段、回执带告警或操作间状态可能变化时再查询。
7. 外部作业用 record_job_observation 登记调度器命名空间、作业 ID、观测状态、时间和日志路径。
   也可用 list_external_jobs 单独查询上次观测。
   将调度器观测与 finish_analysis 登记的运行结果分开处理。
"""


AGENT_INSTRUCTIONS = """外部作业交接。新任务用 get_context 同查上游和目标节点，再用 start_handoff。
续接用 resume_session，再用 finish_handoff。两次写入各用独立幂等键，重试复用原请求。
成功回执已核对落库状态，无告警且字段齐全时无需重读。作业状态与运行有效性、科研确认分别判断。"""


def build_server(root: Path, *, agent: bool = False) -> Any:
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.types import CallToolResult, TextContent
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise SystemExit(
            f"未安装 MCP SDK：pip install 'bioflow[mcp]'（错误：{exc}）"
        ) from exc

    server = MCPServer(name="bioflow", version=__version__, instructions=AGENT_INSTRUCTIONS if agent else INSTRUCTIONS)
    root = root.resolve()

    def compact_reply(payload: dict[str, Any]) -> Any:
        # Keep structured clients and text-only clients on the same JSON contract.
        encoded = canonical_json(payload)
        return CallToolResult(
            content=[TextContent(type="text", text=encoded)],
            structured_content=json.loads(encoded),
        )

    if agent:
        @server.tool(name="resume_session", description="按会话键恢复运行、输入和作业观测", structured_output=False)
        def resume_job(session_key: str) -> Any:
            return compact_reply(tools.resume_session(root, session_key))

        @server.tool(name="get_context", description="查可用上游与产物，同时按目标节点名和模块名返回 targets", structured_output=False)
        def agent_context(query: str, target_node: str | None = None, target_module: str | None = None) -> Any:
            return compact_reply(tools.handoff_context(root, query, target_node, target_module))

        @server.tool(description="一次登记运行、作业和会话检查点，返回已提交的 ID 与状态", structured_output=False)
        def start_handoff(node_id: str, spec: HandoffStart) -> Any:
            return compact_reply(tools.start_handoff(root, node_id, spec))

        @server.tool(description="更新同一作业并结束原运行，返回已提交状态、退出码和产物", structured_output=False)
        def finish_handoff(run_id: str, spec: HandoffFinish) -> Any:
            return compact_reply(tools.finish_handoff(root, run_id, spec))

        return server

    @server.tool(description="按会话键恢复任务、参数、输入、作业和分支状态，可指定模块及分支 ID",
                 structured_output=False)
    def resume_session(session_key: str, module_id: str | None = None, branch_id: str | None = None) -> Any:
        return compact_reply(tools.resume_session(root, session_key, module_id=module_id, branch_id=branch_id))

    @server.tool(description="读取项目文档、模块布局、分支与可用结果。续读用 document 和 next_offset 的值作 offset",
                 structured_output=False)
    def open_project(
        module: str | None = None, branch: str | None = None, query: str | None = None,
        document: Literal["rules", "progress", "parameters"] | None = None,
        offset: int = 0, branch_offset: int = 0,
    ) -> Any:
        return compact_reply(tools.open_project(
            root, module=module, branch=branch, query=query, document=document,
            offset=offset, branch_offset=branch_offset,
        ))

    @server.tool(description="从已有运行 ID 列表 tips 创建命名探索分支，不接受或剪枝其他分支")
    def create_branch(name: str, tips: list[str], module_id: str | None = None) -> dict[str, Any]:
        return tools.create_branch(root, name, tips, module_id)

    @server.tool(description="项目状态、模块、运行计数与告警（只读）")
    def get_project_status(module_id: str | None = None) -> dict[str, Any]:
        return tools.get_project_status(root, module_id)

    @server.tool(description="当前适用的项目规范与来源（只读）")
    def get_project_policy(module_id: str | None = None) -> dict[str, Any]:
        return tools.get_project_policy(root, module_id)

    @server.tool(
        description="按任务检索可用运行和产物，默认精简；detail=full 返回策略和完整来源（只读）",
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
        detail: Literal["compact", "full"] = "compact",
    ) -> Any:
        return compact_reply(tools.get_context(
            root, query, module_id, branch_id, include_history, max_chars,
            review_status=review_status, session_key=session_key, detail=detail,
        ))

    @server.tool(description="按 ID、会话键或范围恢复检查点，核对引用的当前状态（只读）")
    def get_checkpoint(
        checkpoint_id: str | None = None,
        session_key: str | None = None,
        module_id: str | None = None,
        branch_id: str | None = None,
    ) -> dict[str, Any]:
        return tools.get_checkpoint(
            root, checkpoint_id=checkpoint_id, session_key=session_key,
            module_id=module_id, branch_id=branch_id,
        )

    @server.tool(description="依赖图（节点与边，只读）")
    def get_analysis_graph(
        module_id: str | None = None,
        branch_id: str | None = None,
        run_id: str | None = None,
        depth: int | None = None,
    ) -> dict[str, Any]:
        return tools.get_analysis_graph(root, module_id, branch_id, run_id, depth)

    @server.tool(description="查看单个运行的依赖、成果与事件（只读）")
    def inspect_node(run_id: str) -> dict[str, Any]:
        return tools.inspect_node(root, run_id)

    @server.tool(description="查找逻辑节点及登记用 node_id；支持名称、方法类型或 ID，模块支持名称、相对路径或 ID")
    def find_nodes(query: str | None = None, module: str | None = None, limit: int = 20) -> dict[str, Any]:
        return tools.find_nodes(root, query=query, module=module, limit=limit)

    @server.tool(description="比较至少两个分支（名称或 ID）的参数、状态、证据、成果和共享运行")
    def compare_branches(branches: list[str]) -> dict[str, Any]:
        return tools.compare_branches(root, branches)

    @server.tool(description="取回既有计划的用户审批说明、影响范围与当前可审批状态（只读）")
    def get_plan_approval(plan_id: str) -> dict[str, Any]:
        return tools.get_plan_approval(root, plan_id)

    @server.tool(description="按运行、调度器命名空间或作业 ID 查询持久化的最后观测（只读）")
    def list_external_jobs(
        run_id: str | None = None, scheduler: str | None = None,
        job_id: str | None = None, limit: int = 20,
    ) -> dict[str, Any]:
        return tools.list_external_jobs(root, run_id=run_id, scheduler=scheduler, job_id=job_id, limit=limit)

    @server.tool(description="列出成果及其存储/指纹状态（只读）")
    def list_artifacts(
        run_id: str | None = None,
        branch_id: str | None = None,
        valid_only: bool = True,
    ) -> dict[str, Any]:
        return tools.list_artifacts(root, run_id, branch_id, valid_only)

    @server.tool(description="规范校验，manual 项需人工确认（只读）")
    def validate_outputs(
        module_id: str | None = None, run_id: str | None = None
    ) -> dict[str, Any]:
        return tools.validate_outputs(root, module_id, run_id)

    @server.tool(description="级联失效影响预览（只读，不改变状态）")
    def preview_invalidation(run_id: str, reason: str) -> dict[str, Any]:
        return tools.preview_invalidation(root, run_id, reason)

    @server.tool(description="剪枝影响与冲突预览（只读）")
    def preview_prune(
        branch_ids: list[str], keep: list[str] | None = None
    ) -> dict[str, Any]:
        return tools.preview_prune(root, branch_ids, keep)

    @server.tool(description="正式进度更新差异预览（只读）")
    def preview_progress(
        module_id: str,
        summary_line: str | None = None,
        section_lines: list[str] | None = None,
    ) -> dict[str, Any]:
        return tools.preview_progress(root, module_id, summary_line, section_lines)

    @server.tool(description="生成失效、分支接受或剪枝的待审批计划及用户说明；用户批准后凭令牌应用")
    def prepare_approval(request: ApprovalSpec) -> dict[str, Any]:
        return tools.prepare_approval(root, request)

    @server.tool(description="登记初始状态为 registered 的分析运行；重试时复用 idempotency_key 和参数")
    def register_analysis(node_id: str, run_spec: RunSpec) -> dict[str, Any]:
        return tools.register_analysis(root, node_id, run_spec)

    @server.tool(description="登记外部作业 ID、调度器观测状态、观测时间和项目内日志路径")
    def record_job_observation(run_id: str, observation: ExternalJobObservationSpec) -> dict[str, Any]:
        return tools.record_job_observation(root, run_id, observation)

    @server.tool(
        description="登记运行结束并返回已提交的状态、退出码和产物；detail=full 返回完整运行记录",
        structured_output=False,
    )
    def finish_analysis(
        run_id: str, finish_spec: FinishSpec, detail: Literal["compact", "full"] = "compact",
    ) -> Any:
        return compact_reply(tools.finish_analysis(root, run_id, finish_spec, detail=detail))

    @server.tool(description="登记成果文件（不复制大数据）")
    def register_artifact(
        artifact_spec: dict[str, Any], run_id: str | None = None
    ) -> dict[str, Any]:
        return tools.register_artifact(root, artifact_spec, run_id)

    @server.tool(
        description="持久化会话检查点并返回已保存的 ID、会话键和任务引用；detail=full 回显完整检查点",
        structured_output=False,
    )
    def save_checkpoint(
        checkpoint_spec: CheckpointSpec, detail: Literal["compact", "full"] = "compact",
    ) -> Any:
        return compact_reply(tools.save_checkpoint(root, checkpoint_spec, detail=detail))

    @server.tool(description="应用失效计划（需要 CLI 签发的一次性令牌）")
    def invalidate_node(approved_plan_token: str) -> dict[str, Any]:
        return tools.invalidate_node(root, approved_plan_token)

    @server.tool(description="接受分支（需要一次性令牌；不自动剪枝）")
    def accept_branch(approved_plan_token: str) -> dict[str, Any]:
        return tools.accept_branch(root, approved_plan_token)

    @server.tool(description="逻辑剪枝分支（需要一次性令牌；不删除文件）")
    def prune_branch(approved_plan_token: str) -> dict[str, Any]:
        return tools.prune_branch(root, approved_plan_token)

    return server


def run_stdio(root: Path, *, agent: bool = False) -> None:
    session = None
    try:
        session = Session.open(project=str(root), interface="mcp")
        session.close()
    except Exception as exc:  # noqa: BLE001
        print(f"BioFlow MCP 启动失败：{exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    server = build_server(root, agent=agent)
    print(f"BioFlow MCP 已启动，项目根：{root}", file=sys.stderr)
    server.run("stdio")
