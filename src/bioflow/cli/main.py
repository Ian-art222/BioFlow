"""BioFlow CLI (Typer).

The CLI is a thin adapter: argument parsing, rendering and exit codes only.
All business rules live in ``bioflow.services`` and are shared with MCP.
"""

from __future__ import annotations

import functools
import json
import sys
from pathlib import Path
from typing import Any

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.pretty import Pretty

from .. import __version__
from ..core.errors import BioFlowError, UsageError
from ..core.ids import current_actor
from ..core.models import (
    ArtifactSpec,
    CheckpointSpec,
    ClaimSpec,
    DecisionSpec,
    FinishSpec,
    ParameterEventSpec,
    ProgressUpdateSpec,
    ReviewStatus,
    RunSpec,
)
from ..runtime import Session
from ..services import artifacts as artifacts_service
from ..services import branches as branches_service
from ..services import checkpoints as checkpoints_service
from ..services import (
    claim_review,
    claims,
    decisions,
    dependency_versions,
    discovery,
    handoff,
    numbers,
    overview,
    package,
    proposals,
    scaffold,
    upgrades,
    versions,
)
from ..services import cleanup as cleanup_service
from ..services import context as context_service
from ..services import doctor as doctor_service
from ..services import environment as environment_service
from ..services import index as index_service
from ..services import modules as modules_service
from ..services import nodes as nodes_service
from ..services import parameters as parameters_service
from ..services import plans as plans_service
from ..services import progress as progress_service
from ..services import project as project_service
from ..services import recovery as recovery_service
from ..services import validators as validators_service
from . import rendering

app = typer.Typer(
    help="BioFlow - 本地优先的生信项目管理与分析规范化工具",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
workspace_app = typer.Typer(help="维护工作区程序副本", no_args_is_help=True)
module_app = typer.Typer(help="登记与准备分析模块", no_args_is_help=True)
node_app = typer.Typer(help="逻辑节点与运行登记", no_args_is_help=True)
run_app = typer.Typer(help="分析运行登记与检查", no_args_is_help=True)
dependency_app = typer.Typer(help="查看和修正已登记的上游版本", no_args_is_help=True)
branch_app = typer.Typer(help="探索分支", no_args_is_help=True)
proposal_app = typer.Typer(help='运行版本变更审阅', no_args_is_help=True)
plan_app = typer.Typer(help="操作计划（预览-确认-应用）", no_args_is_help=True)
version_app = typer.Typer(help="成果版本与回收站", no_args_is_help=True)
artifact_app = typer.Typer(help="成果登记与归档", no_args_is_help=True)
claim_app = typer.Typer(help="陈述与证据版本", no_args_is_help=True)
decision_app = typer.Typer(help="任务决策与人工审阅", no_args_is_help=True)
checkpoint_app = typer.Typer(help="会话检查点", no_args_is_help=True)
progress_app = typer.Typer(help="正式进度文档", no_args_is_help=True)
params_app = typer.Typer(help="参数与环境记录", no_args_is_help=True)
config_app = typer.Typer(help="项目规范", no_args_is_help=True)
index_app = typer.Typer(help="检索索引（FTS5）", no_args_is_help=True)
env_app = typer.Typer(help="环境观测（固定探针，不执行分析脚本）", no_args_is_help=True)

for name, sub in (
    ("workspace", workspace_app),
    ("module", module_app),
    ("node", node_app),
    ("run", run_app),
    ("dependency", dependency_app),
    ("branch", branch_app),
    ("proposal", proposal_app),
    ("plan", plan_app),
    ("artifact", artifact_app),
    ("version", version_app),
    ("claim", claim_app),
    ("decision", decision_app),
    ("checkpoint", checkpoint_app),
    ("progress", progress_app),
    ("params", params_app),
    ("config", config_app),
    ("index", index_app),
    ("env", env_app),
):
    app.add_typer(sub, name=name)

console = Console()
err_console = Console(stderr=True)


class State:
    project: str | None = None
    json: bool = False


STATE = State()


# --------------------------------------------------------------------------- #
# Plumbing
# --------------------------------------------------------------------------- #
def _version_callback(value: bool) -> None:
    if value:
        console.print(f"bioflow {__version__}")
        raise typer.Exit(0)


@app.callback()
def main_callback(
    project: str | None = typer.Option(
        None, "--project", "-p", help="项目根目录的绝对路径（默认从当前目录向上查找）"
    ),
    json_output: bool = typer.Option(False, "--json", help="输出标准 JSON envelope"),
    version: bool = typer.Option(
        False, "--version", is_eager=True, callback=_version_callback, help="显示版本"
    ),
) -> None:
    STATE.project = project
    STATE.json = json_output


def _envelope(data: Any, session: Session | None) -> dict[str, Any]:
    warnings: list[Any] = []
    body: Any = data
    if isinstance(data, dict):
        body = dict(data)
        warnings = body.pop("warnings", []) or []
    return {
        "ok": True,
        "project_id": session.project_id if session else None,
        "revision": session.revision if session else None,
        "data": body,
        "warnings": warnings,
        "error": None,
    }


def _print_error(exc: BioFlowError) -> None:
    if STATE.json:
        print(
            json.dumps(
                {
                    "ok": False,
                    "project_id": None,
                    "revision": None,
                    "data": {},
                    "warnings": [],
                    "error": exc.to_dict(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    err_console.print(f"[red]错误[/red] {exc.message}")
    if exc.details:
        err_console.print(Pretty(exc.details))
    if exc.recovery_hint:
        err_console.print(f"[yellow]提示[/yellow] {exc.recovery_hint}")


def _execute(fn, renderer=None, *, needs_session: bool = True, raw_json: bool = False, read_only: bool = False):
    """Run a command and emit either the JSON envelope or a human rendering.

    ``raw_json`` is for ``graph --format json``: plain JSON data on stdout for
    scripts that do not want the envelope.
    """
    session: Session | None = None
    try:
        if needs_session:
            session = Session.open(project=STATE.project, read_only=read_only)
        data = fn(session)
        if STATE.json:
            print(json.dumps(_envelope(data, session), ensure_ascii=False, indent=2))
        elif raw_json:
            print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        else:
            if renderer is None:
                rendering.render_payload(data)
            else:
                renderer(data)
        if isinstance(data, dict) and data.get("dry_run") and data.get("blocked") and not STATE.json:
            raise typer.Exit(4)
    except BioFlowError as exc:
        _print_error(exc)
        raise typer.Exit(exc.exit_code) from None
    except ValidationError as exc:
        err = UsageError("输入校验失败", details={"errors": exc.errors(include_url=False)})
        _print_error(err)
        raise typer.Exit(err.exit_code) from None
    finally:
        if session is not None:
            session.close()


def _load_model(model, path: str):
    try:
        if path == "-":
            raw = sys.stdin.read()
        else:
            raw = Path(path).read_text(encoding="utf-8")
        payload = json.loads(raw)
    except FileNotFoundError:
        raise UsageError("spec 文件不存在", details={"path": path}) from None
    except json.JSONDecodeError as exc:
        raise UsageError("spec 不是合法 JSON", details={"path": path, "error": str(exc)}) from None
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise UsageError(
            "spec 字段校验失败",
            details={"path": path, "errors": exc.errors(include_url=False)},
        ) from None


def _require_choice(*flags: bool, message: str) -> None:
    if sum(1 for f in flags if f) > 1:
        raise UsageError(message)


def _module_ref(session: Session, ref: str) -> dict[str, Any]:
    return modules_service.resolve_module(session, ref)


# --------------------------------------------------------------------------- #
# init / status / config
# --------------------------------------------------------------------------- #
@app.command("init", help="初始化项目（默认 --dry-run 之外才写盘；不覆盖既有配置）")
def cmd_init(
    workspace: bool = typer.Option(False, "--workspace", help="生成项目规则、本地 BioFlow、技能和共享数据目录"),
    dry_run: bool = typer.Option(False, "--dry-run", help="只预览将要创建的内容"),
    name: str | None = typer.Option(None, "--name", help="项目名称"),
    profile: str | None = typer.Option(None, "--profile", help="项目 profile，例如 scRNA-seq"),
    language: str = typer.Option("zh-CN", "--language"),
    agents_snippet: bool = typer.Option(
        False, "--agents-snippet", help="另存 AGENTS.bioflow.md 供手动合并，不覆盖已有项目规则"
    ),
) -> None:
    root = Path(STATE.project).expanduser().resolve() if STATE.project else Path.cwd().resolve()

    def action(_session):
        init = scaffold.init_workspace if workspace else project_service.init_project
        return init(
            root,
            name=name,
            profile=profile,
            language=language,
            dry_run=dry_run,
            actor=current_actor(),
            write_agent_snippet=agents_snippet,
        )

    session = None
    try:
        data = action(None)
        if not dry_run and (workspace or not data.get("already_initialized", True)):
            try:
                session = Session.open(project=str(root))
            except BioFlowError:  # pragma: no cover - init just created it
                session = None
    except BioFlowError as exc:
        _print_error(exc)
        raise typer.Exit(exc.exit_code) from None

    try:
        if STATE.json:
            print(json.dumps(_envelope(data, session), ensure_ascii=False, indent=2))
        else:
            if data.get("dry_run"):
                console.print(f"[bold]初始化预览[/bold] {data['root']}")
                for item in data.get("actions", []):
                    console.print(f"  + {item['path']} ({item['action']})")
                for item in data.get("conflicts", []):
                    console.print(f"  [red]! {item['path']}：{item['reason']}[/red]")
                console.print(f"[dim]{data.get('note', '')}[/dim]")
            else:
                console.print(f"[green]已初始化[/green] {data.get('root')}")
                console.print(f"  project_id: {data.get('project_id')}")
                for path in data.get("created_paths", []):
                    console.print(f"  + {path}")
                if data.get("already_initialized"):
                    console.print(f"[dim]{data.get('note', '')}[/dim]")
    finally:
        if session is not None:
            session.close()


@workspace_app.command("upgrade", help="预览或生成离线升级计划，仅更新项目内的 BioFlow 程序")
def cmd_workspace_upgrade(
    dry_run: bool = typer.Option(False, "--dry-run", help="预览差异（默认）"),
    prepare: bool = typer.Option(False, "--prepare", help="冻结待确认的升级计划"),
) -> None:
    def action(session: Session):
        _require_choice(dry_run, prepare, message="--dry-run 和 --prepare 不能同时使用")
        return upgrades.upgrade_workspace(session, prepare=prepare)

    _execute(action, rendering.render_payload, read_only=not prepare or dry_run)


@workspace_app.command("rollback", help="按已应用的升级计划 ID 恢复上一个程序副本")
def cmd_workspace_rollback(
    upgrade_id: str = typer.Argument(...),
    dry_run: bool = typer.Option(False, "--dry-run"),
    prepare: bool = typer.Option(False, "--prepare"),
) -> None:
    def action(session: Session):
        _require_choice(dry_run, prepare, message="--dry-run 和 --prepare 不能同时使用")
        return upgrades.rollback_workspace(session, upgrade_id, prepare=prepare)

    _execute(action, rendering.render_payload, read_only=not prepare or dry_run)


@app.command("census", help="流式统计大型目录中的文件数量与大小，不读取文件内容")
def cmd_census(module: list[str] | None = typer.Option(None, "--module", "-m")) -> None:
    _execute(lambda session: discovery.census(session, modules=module),
             rendering.render_payload, read_only=True)


@app.command("scan", help="只读扫描已有项目，核对脚本依赖并可选生成登记计划")
def cmd_scan(
    format: str = typer.Option("text", "--format", help="text 或离线审核页 html"),
    review: Path | None = typer.Option(None, "--review", help="读取审核页导出的 JSON 选择"),
    changes: bool = typer.Option(False, "--changes", help="对照已登记文件，只列出变化"),
    module: list[str] | None = typer.Option(None, "--module", "-m", help="限定一级目录，可重复"),
    with_runs: bool = typer.Option(
        False, "--with-runs", help="把脚本及可核对的依赖列为未验证历史运行候选"
    ),
    script: list[str] | None = typer.Option(
        None, "--script", help="只登记指定脚本，传项目相对路径，可重复"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="只读预览（默认）"),
    prepare: bool = typer.Option(False, "--prepare", help="冻结登记计划，使用 --module 或 --review 选择范围"),
) -> None:
    try:
        root, initialized = discovery.locate(STATE.project)
    except BioFlowError as exc:
        _print_error(exc)
        raise typer.Exit(exc.exit_code) from None

    def action(session):
        _require_choice(dry_run, prepare, message="--dry-run 和 --prepare 不能同时使用")
        return discovery.scan(
            root,
            session,
            modules=module,
            with_runs=with_runs,
            scripts=script,
            prepare=prepare,
            format=format,
            review_path=review,
            changes_only=changes,
        )

    _execute(
        action,
        print if format == "html" else rendering.render_scan,
        needs_session=initialized,
        read_only=not prepare or dry_run or changes or format == "html",
    )


@dependency_app.command("review", help="复核仪表盘导出的上游选择，创建新版本计划")
def cmd_dependency_review(
    path: Path = typer.Argument(..., help="仪表盘导出的 dependency.json"),
    prepare: bool = typer.Option(False, "--prepare", help="冻结修正计划"),
) -> None:
    _execute(
        lambda session: dependency_versions.review(session, path, prepare=prepare),
        rendering.render_dependency_revision, read_only=not prepare,
    )


@dependency_app.command("history", help="按运行 ID 查看同一节点各版本的上游差异")
def cmd_dependency_history(run_id: str = typer.Argument(...)) -> None:
    _execute(
        lambda session: dependency_versions.history(session, run_id),
        rendering.render_dependency_history,
        read_only=True,
    )


@dependency_app.command("revise", help="预览修正依赖的新版本，不覆盖原运行")
def cmd_dependency_revise(
    run_id: str = typer.Argument(...),
    reason: str = typer.Option(..., "--reason", help="修正原因"),
    add: list[str] | None = typer.Option(None, "--add", help="新增上游运行 ID，可重复"),
    remove: list[str] | None = typer.Option(None, "--remove", help="移除上游运行 ID，可重复"),
    from_version: int | None = typer.Option(
        None, "--from-version", help="采用同节点指定版本的上游"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="只读预览（默认）"),
    prepare: bool = typer.Option(False, "--prepare", help="冻结修正计划"),
) -> None:
    def action(session):
        _require_choice(dry_run, prepare, message="--dry-run 和 --prepare 不能同时使用")
        return dependency_versions.revise(
            session,
            run_id,
            reason=reason,
            add=add,
            remove=remove,
            from_version=from_version,
            prepare=prepare,
        )

    _execute(action, rendering.render_dependency_revision, read_only=not prepare or dry_run)


@app.command("health", help="只读检查依赖、文件、运行及文档，按严重程度排列")
def cmd_health(
    severity: str | None = typer.Option(None, "--severity", help="error、warning、info"),
    offset: int = typer.Option(0, "--offset"),
    limit: int = typer.Option(50, "--limit", help="每页 1 至 100 项"),
) -> None:
    _execute(
        lambda session: overview.health_report(
            session, severity=severity, offset=offset, limit=limit
        ),
        rendering.render_health,
        read_only=True,
    )


@app.command("handoff", help="从检查点生成只读交接摘要，默认查看最近的检查点")
def cmd_handoff(
    session_key: str | None = typer.Option(None, "--session-key", help="选择指定会话的最近检查点"),
    checkpoint: str | None = typer.Option(None, "--checkpoint", help="选择检查点 ID"),
    limit: int = typer.Option(5, "--limit", help="每类最多 1 至 20 项"),
) -> None:
    _execute(
        lambda session: handoff.brief(
            session, session_key=session_key, checkpoint_id=checkpoint, limit=limit
        ),
        rendering.render_handoff,
        read_only=True,
    )


@app.command("impact", help="评估文件变化对运行、模块和分支的潜在影响")
def cmd_impact(
    path: str | None = typer.Option(None, "--path", help="只追溯一个项目相对路径，可用移动前路径"),
    module: list[str] | None = typer.Option(
        None, "--module", "-m", help="限定变化文件范围，可重复"
    ),
) -> None:
    _execute(
        lambda s: overview.impact(s, path=path, modules=module),
        rendering.render_impact,
        read_only=True,
    )


@app.command("web", help="启动本机只读工作台，按 Ctrl+C 停止")
def cmd_web(
    port: int = typer.Option(8765, "--port", min=0, max=65535),
    review_plan: str | None = typer.Option(None, "--review-plan"),
) -> None:
    from ..web.server import open_server

    try:
        token = None
        if review_plan is not None:
            if not sys.stdin.isatty():
                raise UsageError("请在本机终端输入审阅令牌")
            token = typer.prompt("请输入 CLI 签发的提案令牌", hide_input=True, err=True)
        with open_server(STATE.project, port, review_plan=review_plan, review_token=token) as server:
            mode = "单提案审阅" if server.review else "只读"
            if STATE.json:
                print(json.dumps({"url": server.origin, "read_only": not server.review}), flush=True)
            else:
                print(f"BioFlow {mode}工作台 {server.origin}/  ·  Ctrl+C 停止", flush=True)
            server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        return
    except BioFlowError as exc:
        _print_error(exc)
        raise typer.Exit(exc.exit_code) from None


@app.command("dashboard", help="项目总览、依赖版本、文档状态与文件影响")
def cmd_dashboard(
    format: str = typer.Option("text", "--format", help="text 或离线交互页 html"),
) -> None:
    _execute(
        lambda s: overview.report(s, format),
        print if format == "html" else rendering.render_dashboard,
        read_only=True,
    )


@app.command("status", help="项目、模块、运行与文档状态")
def cmd_status(
    module: str | None = typer.Option(None, "--module", "-m", help="只看一个模块"),
) -> None:
    def action(session: Session):
        module_id = _module_ref(session, module)["id"] if module else None
        return project_service.project_status(session, module_id=module_id)

    _execute(action, rendering.render_status, read_only=True)


@config_app.command("show", help="显示合并后的项目规范及来源")
def cmd_config_show(
    module: str | None = typer.Option(None, "--module", help="显示该模块适用的规范"),
) -> None:
    def action(session: Session):
        mid = _module_ref(session, module)["id"] if module else None
        result = project_service.project_policy(session, mid)
        policy = result.pop("policy")
        fields = ("project", "directories", "documents", "script", "figure", "table",
                  "resources", "context", "cleanup")
        return {**result, **{key: policy[key] for key in fields},
                "note": "未启用工具的规则不应被视为已强制执行"}

    _execute(action, rendering.render_payload, read_only=True)


# --------------------------------------------------------------------------- #
# module
# --------------------------------------------------------------------------- #
@module_app.command("register", help="登记已有一级目录为分析模块（不会创建目录）")
def cmd_module_register(
    path: str = typer.Argument(..., help="已存在的模块目录，例如 '1.数据质控'"),
    name: str | None = typer.Option(None, "--name"),
    profile: str | None = typer.Option(None, "--profile"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    _execute(
        lambda session: modules_service.register_module(
            session, path=path, name=name, profile=profile, dry_run=dry_run
        ),
        rendering.render_payload,
        read_only=dry_run,
    )


@module_app.command("list", help="列出模块")
def cmd_module_list() -> None:
    _execute(
        lambda session: modules_service.list_modules(session),
        lambda data: rendering.render_rows(
            "模块",
            data,
            [
                ("id", "ID"),
                ("name", "名称"),
                ("relpath", "路径"),
                ("nodes", "节点"),
                ("runs", "运行"),
                ("valid", "有效"),
                ("invalidated", "失效"),
            ],
        ),
        read_only=True,
    )


@module_app.command("prepare", help="在已登记模块内创建 Script/Figure/Table/Result 子目录")
def cmd_module_prepare(
    module: str = typer.Argument(..., help="模块 id / 名称 / 相对路径"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    def action(session: Session):
        module_row = _module_ref(session, module)
        return modules_service.prepare_module(session, module_id=module_row["id"], dry_run=dry_run)

    _execute(action, rendering.render_payload, read_only=dry_run)


# --------------------------------------------------------------------------- #
# node / run
# --------------------------------------------------------------------------- #
@node_app.command("create", help="创建逻辑节点")
def cmd_node_create(
    module: str = typer.Option(..., "--module", "-m", help="模块 id / 名称 / 相对路径"),
    name: str = typer.Option(..., "--name", help="逻辑名称，例如 QC"),
    method_type: str | None = typer.Option(None, "--method-type", help="方法类型，例如 Harmony"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    def action(session: Session):
        module_row = _module_ref(session, module)
        return nodes_service.create_node(
            session,
            module_id=module_row["id"],
            logical_name=name,
            method_type=method_type,
            dry_run=dry_run,
        )

    _execute(action, rendering.render_payload, read_only=dry_run)


@node_app.command("list", help="列出节点")
def cmd_node_list(
    module: str | None = typer.Option(None, "--module", "-m"),
) -> None:
    def action(session: Session):
        module_id = _module_ref(session, module)["id"] if module else None
        return nodes_service.list_nodes(session, module_id)

    _execute(
        action,
        lambda data: rendering.render_rows(
            "节点",
            data,
            [
                ("logical_name", "节点"),
                ("method_type", "方法"),
                ("runs", "运行"),
                ("latest_version", "最新版本"),
                ("id", "ID"),
            ],
        ),
        read_only=True,
    )


@run_app.command("register", help="登记一次运行（版本自动递增，输入与参数不可原地改写）")
def cmd_run_register(
    node: str = typer.Option(..., "--node", help="节点 id"),
    spec: str = typer.Option(..., "--spec", help="run spec JSON 文件，或 - 表示 stdin"),
) -> None:
    def action(session: Session):
        model = _load_model(RunSpec, spec)
        return nodes_service.register_run(session, node, model)

    _execute(action, rendering.render_payload)


@run_app.command("finish", help="登记运行完成、实际输出与证据")
def cmd_run_finish(
    run_id: str = typer.Argument(..., help="运行 ID"),
    spec: str = typer.Option(..., "--spec", help="finish spec JSON 文件，或 -"),
) -> None:
    def action(session: Session):
        model = _load_model(FinishSpec, spec)
        run = nodes_service.resolve_run(session, run_id)
        return nodes_service.finish_run(session, run["id"], model)

    _execute(action, rendering.render_payload)


@run_app.command("inspect", help="查看运行详情、依赖、成果与事件")
def cmd_run_inspect(run_id: str = typer.Argument(...)) -> None:
    def action(session: Session):
        run = nodes_service.resolve_run(session, run_id)
        return nodes_service.inspect_run(session, run["id"])

    _execute(action, rendering.render_payload, read_only=True)


@run_app.command("list", help="列出运行")
def cmd_run_list(
    module: str | None = typer.Option(None, "--module", "-m"),
    node: str | None = typer.Option(None, "--node"),
    validity: str | None = typer.Option(None, "--validity", help="valid/invalidated/unknown"),
    module_filter: str | None = typer.Option(None, "--module-id", hidden=True),
) -> None:
    def action(session: Session):
        module_id = None
        if module or module_filter:
            module_id = _module_ref(session, module or module_filter or "")["id"]
        return nodes_service.list_runs(
            session, module_id=module_id, node_id=node, validity=validity
        )

    _execute(
        action,
        lambda data: rendering.render_rows(
            "运行",
            data,
            [
                ("node_name", "节点"),
                ("version", "版本"),
                ("method", "方法"),
                ("execution_status", "执行"),
                ("validity", "有效性"),
                ("review_status", "评审"),
                ("id", "ID"),
            ],
        ),
        read_only=True,
    )


def _invalidate_impl(run_id: str, reason: str, dry_run: bool, prepare: bool) -> None:
    _require_choice(
        dry_run,
        prepare,
        message="请二选一：--dry-run 预览，或 --prepare 生成确认计划（不会直接失效）",
    )
    if not dry_run and not prepare:
        raise UsageError(
            "失效必须先预览或生成计划",
            recovery_hint="bioflow run invalidate <run-id> --reason '...' --dry-run",
        )

    def action(session: Session):
        run = nodes_service.resolve_run(session, run_id)
        if dry_run:
            return nodes_service.preview_invalidation(session, run["id"], reason)
        return nodes_service.invalidate_run(session, run["id"], reason)

    _execute(action, rendering.render_payload, read_only=dry_run)


@node_app.command("invalidate", help="级联失效预览/计划（参数是 Run ID，不接受“最新版本”）")
def cmd_node_invalidate(
    run_id: str = typer.Argument(...),
    reason: str = typer.Option(..., "--reason", help="失效原因（必填）"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    prepare: bool = typer.Option(False, "--prepare"),
) -> None:
    _invalidate_impl(run_id, reason, dry_run, prepare)


@run_app.command("invalidate", help="级联失效（语义明确的标准命令，等同 node invalidate）")
def cmd_run_invalidate(
    run_id: str = typer.Argument(...),
    reason: str = typer.Option(..., "--reason"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    prepare: bool = typer.Option(False, "--prepare"),
) -> None:
    _invalidate_impl(run_id, reason, dry_run, prepare)


@app.command("graph", help="展示依赖图（tree/json/dot/mermaid）")
def cmd_graph(
    format: str = typer.Option("tree", "--format", help="tree | json | dot | mermaid"),
    module: str | None = typer.Option(None, "--module", "-m"),
    branch: str | None = typer.Option(None, "--branch"),
    run_id: str | None = typer.Option(None, "--run"),
    depth: int | None = typer.Option(None, "--depth"),
) -> None:
    def action(session: Session):
        module_id = _module_ref(session, module)["id"] if module else None
        branch_id = branches_service.resolve_branch(session, branch)["id"] if branch else None
        return nodes_service.graph_view(
            session,
            module_id=module_id,
            branch_id=branch_id,
            run_id=run_id,
            depth=depth,
        )

    if format == "html":
        raise UsageError("独立 HTML 依赖图已移除，请运行 bioflow web 查看实时依赖图")
    if format not in {"tree", "json", "dot", "mermaid"}:
        raise UsageError("--format 只能是 tree/json/dot/mermaid")

    def dot(data: dict[str, Any]) -> None:
        console.print(nodes_service.to_dot(data), markup=False, highlight=False)

    def mermaid(data: dict[str, Any]) -> None:
        console.print(nodes_service.to_mermaid(data), markup=False, highlight=False)

    renderer = {
        "tree": rendering.render_graph,
        "dot": dot,
        "mermaid": mermaid,
    }.get(format, dot)
    _execute(action, renderer, raw_json=format == "json", read_only=True)


# --------------------------------------------------------------------------- #
# branch
# --------------------------------------------------------------------------- #
@branch_app.command("create", help="创建探索分支（不改变任何运行状态）")
def cmd_branch_create(
    name: str = typer.Option(..., "--name"),
    tip: list[str] = typer.Option([], "--tip", help="末端运行 ID，可重复"),
    module: str | None = typer.Option(None, "--module", "-m"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    def action(session: Session):
        tips = [nodes_service.resolve_run(session, t)["id"] for t in tip]
        module_id = _module_ref(session, module)["id"] if module else None
        return branches_service.create_branch(
            session, name=name, tips=tips, module_id=module_id, dry_run=dry_run
        )

    _execute(action, rendering.render_payload, read_only=dry_run)


@branch_app.command("list", help="列出分支")
def cmd_branch_list() -> None:
    _execute(
        branches_service.list_branches,
        lambda data: rendering.render_rows(
            "分支",
            data,
            [
                ("name", "分支"),
                ("status", "状态"),
                ("tips", "末端"),
                ("closure_size", "闭包"),
                ("usable", "可用"),
                ("id", "ID"),
            ],
        ),
        read_only=True,
    )


@branch_app.command("show", help="查看分支详情")
def cmd_branch_show(name: str = typer.Argument(...)) -> None:
    _execute(
        lambda session: branches_service.branch_detail(session, name), rendering.render_payload,
        read_only=True,
    )


@branch_app.command("compare", help="比较多个分支的输入、参数、状态与证据")
def cmd_branch_compare(names: list[str] = typer.Argument(...)) -> None:
    _execute(
        lambda session: branches_service.compare_branches(session, names),
        rendering.render_payload,
        read_only=True,
    )


@branch_app.command("accept", help="接受分支（不会自动剪枝其他分支）")
def cmd_branch_accept(
    name: str = typer.Argument(...),
    prepare: bool = typer.Option(False, "--prepare", help="只生成计划，供 MCP 令牌授权后应用"),
) -> None:
    def action(session: Session):
        if prepare:
            return branches_service.prepare_accept(session, name)
        return branches_service.accept_branch(session, name)

    _execute(action, rendering.render_payload)


@branch_app.command("prune", help="剪枝探索分支（先逻辑剪枝，不删文件）")
def cmd_branch_prune(
    names: list[str] = typer.Argument(...),
    keep: list[str] = typer.Option([], "--keep", help="显式保留的分支，可重复"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    prepare: bool = typer.Option(False, "--prepare"),
) -> None:
    _require_choice(
        dry_run, prepare, message="请二选一：--dry-run 或 --prepare"
    )
    if not names:
        raise UsageError("请至少指定一个待剪枝分支")
    if not dry_run and not prepare:
        raise UsageError("剪枝必须先预览或生成计划")

    def action(session: Session):
        if dry_run:
            return branches_service.preview_prune(session, names, keep=keep)
        result = branches_service.prepare_prune(session, names, keep=keep)
        if result.get("blocked"):
            return {
                "blocked": True,
                "preview": result["preview"],
                "warnings": ["存在冲突，未生成计划"],
            }
        return result

    _execute(action, rendering.render_payload, read_only=dry_run)


# --------------------------------------------------------------------------- #
# plan
# --------------------------------------------------------------------------- #
@plan_app.command("list", help="列出操作计划")
def cmd_plan_list(
    status: str | None = typer.Option(None, "--status"),
) -> None:
    _execute(
        lambda session: plans_service.list_plans(session, status=status),
        lambda data: rendering.render_rows(
            "计划",
            data,
            [
                ("id", "计划"),
                ("kind", "类型"),
                ("status", "状态"),
                ("base_revision", "修订"),
                ("expires_at", "过期时间"),
            ],
        ),
        read_only=True,
    )


@plan_app.command("show", help="查看计划全文")
def cmd_plan_show(plan_id: str = typer.Argument(...)) -> None:
    _execute(lambda session: plans_service.get_plan(session, plan_id), rendering.render_payload, read_only=True)


@plan_app.command("apply", help="按计划应用变更（需要 digest；逻辑变更）")
def cmd_plan_apply(
    plan_id: str = typer.Argument(...),
    digest: str = typer.Option(..., "--digest", help="计划 digest"),
    token: str | None = typer.Option(None, "--token", help="CLI 签发的计划令牌"),
) -> None:
    _execute(
        lambda session: plans_service.apply_plan(
            session, plan_id, digest=digest, token=token
        ),
        rendering.render_payload,
    )


@plan_app.command("approve", help="为计划签发一次性令牌（供 MCP 变更工具使用）")
def cmd_plan_approve(plan_id: str = typer.Argument(...)) -> None:
    _execute(
        lambda session: plans_service.approve_plan(session, plan_id), rendering.render_payload
    )


# --------------------------------------------------------------------------- #
# artifacts
# --------------------------------------------------------------------------- #
@version_app.command("add", help="以一次成功运行的输出登记成果版本，并预览旧版回收范围")
def cmd_version_add(
    run_id: str,
    reason: str = typer.Option(..., "--reason", help="改动说明"),
    files: list[str] | None = typer.Option(None, "--file", help="限定输出相对路径，可重复"),
) -> None:
    _execute(lambda s: versions.add(s, run_id, reason=reason, files=files), rendering.render_payload)


@version_app.command("list", help="查看当前、候选和已归档的成果版本")
def cmd_version_list() -> None:
    _execute(versions.history, rendering.render_versions, read_only=True)


@version_app.command("switch", help="切换当前版本，先还原目标，再归档旧文件。默认只预览")
def cmd_version_switch(
    run_id: str,
    keep: int = typer.Option(1, "--keep", help="含目标在内保留最近使用的 N 版，0 全保留"),
    prepare: bool = typer.Option(False, "--prepare", help="生成待确认计划"),
) -> None:
    _execute(lambda s: versions.switch(s, run_id, keep=keep, prepare=prepare),
             rendering.render_payload, read_only=not prepare)


@version_app.command("recycle", help="将非当前版本的独占文件移入回收站。默认只预览")
def cmd_version_recycle(run_id: str, prepare: bool = typer.Option(False, "--prepare")) -> None:
    _execute(lambda s: versions.recycle(s, run_id, prepare=prepare),
             rendering.render_payload, read_only=not prepare)


@version_app.command("restore", help="仅将本版已归档文件还原至原位。默认只预览")
def cmd_version_restore(run_id: str, prepare: bool = typer.Option(False, "--prepare")) -> None:
    _execute(lambda s: versions.restore(s, run_id, prepare=prepare),
             rendering.render_payload, read_only=not prepare)


@artifact_app.command("register", help="登记成果文件（不复制大文件）")
def cmd_artifact_register(
    spec: str = typer.Option(..., "--spec", help="artifact spec JSON"),
) -> None:
    def action(session: Session):
        model = _load_model(ArtifactSpec, spec)
        return artifacts_service.register_artifact(session, model)

    _execute(action, rendering.render_payload)


@artifact_app.command("list", help="列出成果")
def cmd_artifact_list(
    run_id: str | None = typer.Option(None, "--run"),
    branch: str | None = typer.Option(None, "--branch"),
    valid_only: bool = typer.Option(False, "--valid-only", help="只显示当前有效成果"),
) -> None:
    def action(session: Session):
        run = nodes_service.resolve_run(session, run_id)["id"] if run_id else None
        branch_id = branches_service.resolve_branch(session, branch)["id"] if branch else None
        return artifacts_service.artifact_entries(
            session, run_id=run, branch_id=branch_id, valid_only=valid_only
        )

    _execute(
        action,
        lambda data: rendering.render_rows(
            "成果",
            data,
            [
                ("relpath", "路径"),
                ("kind", "类型"),
                ("storage_status", "存储"),
                ("exists", "存在"),
                ("drift", "指纹"),
                ("size_bytes", "字节"),
                ("id", "ID"),
            ],
        ),
        read_only=True,
    )


@artifact_app.command("archive", help="安全归档预览/计划（同设备普通文件，不覆盖）")
def cmd_artifact_archive(
    run_id: list[str] | None = typer.Option(None, "--run", help="运行 ID，可重复"),
    branch: str | None = typer.Option(None, "--branch", help="分支名"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    prepare: bool = typer.Option(False, "--prepare"),
) -> None:
    _require_choice(dry_run, prepare, message="请二选一：--dry-run 或 --prepare")
    if not dry_run and not prepare:
        raise UsageError("归档必须先预览或生成计划", recovery_hint="加 --dry-run")

    def action(session: Session):
        run_ids = list(dict.fromkeys(run_id or []))
        branch_names = [branch] if branch else None
        if dry_run:
            return cleanup_service.collect_archive_candidates(
                session, run_ids=run_ids, branch_names=branch_names
            )
        return cleanup_service.prepare_archive(
            session, run_ids=run_ids, branch_names=branch_names
        )

    _execute(action, rendering.render_payload, read_only=dry_run)


@artifact_app.command("restore", help="从归档恢复（不覆盖现存文件）")
def cmd_artifact_restore(
    artifact_ids: list[str] = typer.Argument(...),
    prepare: bool = typer.Option(False, "--prepare", help="默认只预览；--prepare 生成计划"),
) -> None:
    def action(session: Session):
        if prepare:
            return cleanup_service.prepare_restore(session, artifact_ids)
        plan = cleanup_service.preview_restore(session, artifact_ids)
        plan["note"] = "预览完成；加 --prepare 生成可应用计划"
        return plan

    _execute(action, rendering.render_payload, read_only=not prepare)


@app.command("gc", help="查看已归档对象；永久回收需 --purge 预览与计划")
def cmd_gc(
    purge: list[str] | None = typer.Option(
        None, "--purge", help="要永久回收的 artifact ID，可重复；需配合 --dry-run/--prepare"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="预览回收影响，不写盘"),
    prepare: bool = typer.Option(False, "--prepare", help="生成冻结的回收计划"),
) -> None:
    if not purge:
        if dry_run or prepare:
            raise UsageError(
                "--dry-run/--prepare 需要同时指定 --purge <artifact-id>",
                recovery_hint="bioflow gc 查看可回收对象",
            )
        _execute(
            lambda session: cleanup_service.gc_candidates(session), rendering.render_payload,
            read_only=not prepare,
        )
        return
    _require_choice(dry_run, prepare, message="永久回收必须明确选择 --dry-run 或 --prepare")

    def action(session: Session):
        if dry_run:
            return cleanup_service.collect_purge_candidates(session, purge)
        return cleanup_service.prepare_purge(session, purge)

    _execute(action, rendering.render_payload, read_only=not prepare)


# --------------------------------------------------------------------------- #
# context / checkpoint
# --------------------------------------------------------------------------- #
@app.command("context", help="获取与任务相关的有效上下文（默认屏蔽失效/拒绝结论）")
def cmd_context(
    detail: str = typer.Option(
        "full", "--detail", help="auto 按任务选择，task 精选，index 仅列候选，summary 省略参数，compact 精简，full 完整"
    ),
    query: str | None = typer.Option(None, "--query", "-q"),
    module: str | None = typer.Option(None, "--module", "-m"),
    branch: str | None = typer.Option(None, "--branch"),
    include_history: bool | None = typer.Option(
        None, "--include-history/--no-include-history", help="诊断模式：显示历史运行"
    ),
    max_chars: int | None = typer.Option(None, "--max-chars"),
    top_k: int | None = typer.Option(None, "--top-k"),
    cursor: str | None = typer.Option(None, "--cursor"),
    since: str | None = typer.Option(None, "--since", help="start 获取首页快照，传上次标识或 checkpoint 比较变化"),
    since_file: Path | None = typer.Option(None, "--since-file", help="与上次 --json 导出的首页快照逐项比较"),
    review_status: ReviewStatus | None = typer.Option(None, "--review-status"),
    session_key: str | None = typer.Option(None, "--session-key", help="按会话键查找检查点"),
) -> None:
    def action(session: Session):
        module_id = _module_ref(session, module)["id"] if module else None
        branch_id = branches_service.resolve_branch(session, branch)["id"] if branch else None
        return context_service.get_context(
            session,
            detail=detail,
            query=query,
            module_id=module_id,
            branch_id=branch_id,
            include_history=include_history,
            max_chars=max_chars,
            top_k=top_k,
            cursor=cursor,
            since=since,
            since_file=since_file,
            review_status=review_status,
            session_key=session_key,
        )

    _execute(action, rendering.render_payload, read_only=True)


@proposal_app.command("replay", help="核对审阅快照与当前观察，不自动重试")
def cmd_proposal_replay(plan_id: str) -> None:
    _execute(lambda s: proposals.replay(s, plan_id), read_only=True)


@proposal_app.command("withdraw", help="按回放摘要准备撤销计划，保留历史")
def cmd_proposal_withdraw(plan_id: str, digest: str = typer.Option(..., "--digest")) -> None:
    _execute(lambda s: proposals.prepare_withdrawal(s, plan_id, digest))


@proposal_app.command("prepare", help="按已核对的预览摘要冻结审阅提案")
def cmd_proposal_prepare(before: str, after: str, digest: str = typer.Option(...,"--digest")) -> None:
    _execute(lambda s: proposals.prepare(s, before, after, digest))


@proposal_app.command("redo", help="为目标运行列出拓扑有序的重做建议")
def cmd_proposal_redo(targets: list[str] = typer.Argument(...)) -> None:
    _execute(lambda s: proposals.redo(s, targets), read_only=True)


@proposal_app.command("preview", help="只读比较同一节点的两个运行版本")
def cmd_proposal_preview(before: str, after: str) -> None:
    _execute(lambda s: proposals.preview(s, before, after), read_only=True)


@claim_app.command("export", help="输出单文件证据包 JSON，可重定向到新文件")
def cmd_claim_export(version_id: str) -> None:
    _execute(lambda s: package.build(s, version_id), raw_json=True, read_only=True)


@claim_app.command("verify", help="在项目外离线核对证据包")
def cmd_claim_verify(path: Path) -> None:
    _execute(lambda _: package.verify_file(path), needs_session=False)


@claim_app.command("show", help="按版本审阅陈述，或从文件反查关联陈述")
def cmd_claim_show(
    version_id: str | None = typer.Option(None, "--version-id"),
    path: str | None = typer.Option(None, "--path"),
    offset: int = typer.Option(0, "--offset"),
    limit: int = typer.Option(20, "--limit"),
) -> None:
    _execute(
        lambda s: claim_review.page(s, version_id=version_id, path=path, offset=offset, limit=limit),
        read_only=True,
    )


@claim_app.command("check", help="按登记版本、分组及主键核对数值")
def cmd_claim_check(version_id: str = typer.Argument(...)) -> None:
    _execute(lambda s: numbers.check(s, version_id), read_only=True)


@claim_app.command("register", help="登记待审陈述版本与证据定位")
def cmd_claim_register(spec: str = typer.Option(..., "--spec")) -> None:
    _execute(lambda s: claims.register(s, _load_model(ClaimSpec, spec)))


@decision_app.command("propose", help="记录待人工审阅的运行选择和理由")
def cmd_decision_propose(spec: str = typer.Option(..., "--spec")) -> None:
    _execute(lambda s: decisions.propose(s, _load_model(DecisionSpec, spec)))


@decision_app.command("show", help="分开查看当前选择、待审建议与历史决策")
def cmd_decision_show(task_id: str = typer.Option(..., "--task-id")) -> None:
    _execute(lambda s: decisions.history(s, task_id), read_only=True)


@decision_app.command("review", help="在本地终端明确接受或拒绝建议")
def cmd_decision_review(
    decision_id: str = typer.Argument(...),
    accept: bool = typer.Option(..., "--accept/--reject"),
) -> None:
    def confirm(row):
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            return False
        typer.echo(json.dumps(row, ensure_ascii=False, indent=2), err=True)
        label = "接受" if accept else "拒绝"
        return typer.prompt(f"如确认{label}，请输入上方完整决策 ID", err=True) == row["id"]

    _execute(lambda s: decisions.review(s, decision_id, accept=accept, confirm=confirm))


@checkpoint_app.command("save", help="保存临时会话检查点（不改正式进度）")
def cmd_checkpoint_save(spec: str = typer.Option(..., "--spec")) -> None:
    def action(session: Session):
        model = _load_model(CheckpointSpec, spec)
        return checkpoints_service.save_checkpoint(session, model)

    _execute(action, rendering.render_payload)


@app.command("hook",help="从标准输入接收单个模型用量或外部作业事件")
def cmd_hook(
    session_key: str | None = typer.Option(None, "--session-key"),
    stream: bool = typer.Option(False, "--stream", help="持续接收 JSONL，仅采集用量回执"),
) -> None:
    from ..services import hooks

    consume = hooks.consume_stream if stream else hooks.consume
    _execute(lambda session: consume(session, sys.stdin.buffer, session_key=session_key),
             rendering.render_payload)


@app.command("codex-hook", help="使用 Codex 原生命令 Hook 协议，按任务恢复记忆和登记用量")
def cmd_codex_hook(
    session_key: str = typer.Option(..., "--session-key"),
    print_config: bool = typer.Option(False, "--print-config", help="只输出 hooks.json 片段"),
) -> None:
    from ..services import hooks

    # Hook stdout must be the raw Codex response, even when --json is present.
    try:
        if print_config:
            reply = hooks.codex_config(
                STATE.project, Path(sys.argv[0]).absolute(), session_key=session_key
            )
        else:
            reply = hooks.codex(STATE.project, sys.stdin.buffer, session_key=session_key)
    except BioFlowError as exc:
        typer.echo(exc.message, err=True)
        raise typer.Exit(exc.exit_code) from None
    print(json.dumps(reply, ensure_ascii=False))


@app.command("tokens", help="按模型回执统计 Token 用量")
def cmd_tokens(
    file: Path | None = typer.Option(None, "--file", help="显式指定 JSON 或 JSONL 用量文件"),
    session_key: str | None = typer.Option(None, "--session-key", help="汇总该会话的检查点用量"),
) -> None:
    from ..services import token_usage

    _execute(
        lambda session: token_usage.report(session, file=file, session_key=session_key),
        rendering.render_payload, needs_session=file is None and session_key is not None, read_only=True,
    )


@checkpoint_app.command("memory", help="压缩最近同一任务的检查点，复核当前引用")
def cmd_checkpoint_memory(
    task_id: str | None = typer.Option(None, "--task-id"),
    session_key: str = typer.Option(..., "--session-key"),
    module: str | None = typer.Option(None, "--module", "-m"),
    branch: str | None = typer.Option(None, "--branch"),
    compare_session: str | None = typer.Option(None,"--compare-session"),
    max_chars: int | None = typer.Option(None, "--max-chars"),
    since: str | None = typer.Option(None, "--since"),
    since_file: Path | None = typer.Option(None,"--since-file",help="与先前导出的任务记忆快照比较"),
) -> None:
    def action(session: Session):
        module_id = _module_ref(session, module)["id"] if module else None
        branch_id = branches_service.resolve_branch(session, branch)["id"] if branch else None
        result = checkpoints_service.resume_session(
            session, session_key=session_key, module_id=module_id, branch_id=branch_id,
            task_id=task_id, detail="memory", max_chars=max_chars, since=since, compare_session=compare_session, since_file=since_file,
        )
        if result is None:
            raise UsageError("没有找到检查点")
        return result

    _execute(action, rendering.render_payload, read_only=True)


@checkpoint_app.command("show", help="读取检查点并重查其引用是否仍有效")
def cmd_checkpoint_show(
    task_id: str | None = typer.Option(None, "--task-id"),
    task_name: str | None = typer.Option(None, "--task-name", help="按任务名列出候选，不合并历史"),
    checkpoint_id: str | None = typer.Option(None, "--id"),
    latest: bool = typer.Option(True, "--latest"),
    session_key: str | None = typer.Option(None, "--session-key"),
    module: str | None = typer.Option(None, "--module", "-m"),
    branch: str | None = typer.Option(None, "--branch"),
) -> None:
    def action(session: Session):
        module_id = _module_ref(session, module)["id"] if module else None
        branch_id = branches_service.resolve_branch(session, branch)["id"] if branch else None
        result = checkpoints_service.show_checkpoint(
            session, task_id=task_id, task_name=task_name,
            checkpoint_id=checkpoint_id, session_key=session_key,
            module_id=module_id, branch_id=branch_id,
        )
        if result is None:
            raise UsageError("没有找到检查点")
        return result

    _execute(action, rendering.render_payload, read_only=True)


# --------------------------------------------------------------------------- #
# progress / params
# --------------------------------------------------------------------------- #
@progress_app.command("preview", help="预览正式进度文档的更新差异（只读）")
def cmd_progress_preview(
    module: str | None = typer.Option(None, "--module", "-m", help="目标模块（使用 --spec 时可省略）"),
    summary: str | None = typer.Option(None, "--summary", help="速览行内容"),
    line: list[str] = typer.Option([], "--line", help="模块记录中的一行，可重复"),
    append: bool = typer.Option(False, "--append", help="保留原有记录并在模块末尾追加"),
    spec: str | None = typer.Option(None, "--spec", help="progress spec JSON"),
    prepare: bool = typer.Option(False, "--prepare", help="生成可应用计划"),
) -> None:
    if not spec and not module:
        raise UsageError("请使用 --module 指定目标模块，或提供 --spec")

    def action(session: Session):
        if spec:
            model = _load_model(ProgressUpdateSpec, spec)
            model.append = model.append or append
            model.module_id = _module_ref(session, model.module_id)["id"]
        else:
            model = ProgressUpdateSpec(
                module_id=_module_ref(session, module)["id"],
                summary_line=summary,
                section_lines=line,
                append=append,
            )
        if prepare:
            return progress_service.prepare_progress_update(session, model)
        preview = progress_service.preview_progress(session, model)
        preview.pop("new_text", None)
        return preview

    _execute(action, _render_progress, read_only=not prepare)


@progress_app.command("inspect", help="只读检查正式进度文档结构与可配置标题")
def cmd_progress_inspect() -> None:
    _execute(
        lambda session: progress_service.inspect_progress(session),
        rendering.render_payload, read_only=True,
    )


def _render_progress(data: dict[str, Any]) -> None:
    if data.get("diff") is not None:
        rendering.render_diff(data["diff"])
    if data.get("plan"):
        rendering.render_payload(data)
    for warning in data.get("warnings", []):
        console.print(f"[yellow]! {warning}[/yellow]")


@progress_app.command("apply", help="按计划更新正式进度（明确确认）")
def cmd_progress_apply(
    plan: str = typer.Option(..., "--plan"),
    digest: str = typer.Option(..., "--digest"),
) -> None:
    _execute(
        lambda session: plans_service.apply_plan(session, plan, digest=digest),
        rendering.render_payload,
    )


@progress_app.command("adopt-template", help="显式采用内置进度模板（仅在文档缺失时）")
def cmd_progress_adopt(dry_run: bool = typer.Option(False, "--dry-run")) -> None:
    _execute(
        lambda session: progress_service.adopt_builtin_template(session, dry_run=dry_run),
        rendering.render_payload,
        read_only=dry_run,
    )


@params_app.command("list", help="列出运行中登记的实际参数与环境")
def cmd_params_list(
    run_id: str | None = typer.Option(None, "--run"),
    module: str | None = typer.Option(None, "--module", "-m"),
) -> None:
    def action(session: Session):
        run = nodes_service.resolve_run(session, run_id)["id"] if run_id else None
        module_id = _module_ref(session, module)["id"] if module else None
        return parameters_service.list_parameters(session, run_id=run, module_id=module_id)

    _execute(action, rendering.render_payload, read_only=True)


@params_app.command("inspect", help="只读核对参数模板、模块标题层级和重复项")
def cmd_params_inspect() -> None:
    _execute(progress_service.inspect_parameters, rendering.render_payload, read_only=True)


@params_app.command("preview", help="按模块预览正式参数正文变更，需已有文档和参考模板")
def cmd_params_preview(
    module: str = typer.Option(..., "--module", "-m"),
    section: str = typer.Option(..., "--section", help="模块正文或追加内容，不含模块标题"),
    append: bool = typer.Option(False, "--append", help="保留原有参数，在末尾追加变更记录"),
    prepare: bool = typer.Option(False, "--prepare", help="生成待审计划，使用 plan apply 应用"),
) -> None:
    def action(session: Session):
        mid = _module_ref(session, module)["id"]
        return progress_service.preview_parameters(session, mid, section, prepare=prepare, append=append)

    _execute(action, _render_progress, read_only=not prepare)


@params_app.command("record", help="记录参数变化（默认未确认）")
def cmd_params_record(spec: str = typer.Option(..., "--spec")) -> None:
    def action(session: Session):
        model = _load_model(ParameterEventSpec, spec)
        model.module_id = _module_ref(session, model.module_id)["id"]
        return parameters_service.record_parameter_event(session, model)

    _execute(action, rendering.render_payload)


# --------------------------------------------------------------------------- #
# validate / doctor / mcp
# --------------------------------------------------------------------------- #
@app.command("validate", help="规范校验（可自动检查的部分 + 人工检查项）")
def cmd_validate(
    module: str | None = typer.Option(None, "--module", "-m"),
    run_id: str | None = typer.Option(None, "--run"),
    deep: bool = typer.Option(
        False, "--deep", help="深度检查：语法、TIFF/PDF DPI、XLSX 样式（需可选依赖）"
    ),
) -> None:
    def action(session: Session):
        module_id = _module_ref(session, module)["id"] if module else None
        run = nodes_service.resolve_run(session, run_id)["id"] if run_id else None
        return validators_service.validate_outputs(
            session, module_id=module_id, run_id=run, deep=deep
        )

    _execute(action, rendering.render_validation, read_only=True)


@app.command("doctor", help="数据库、路径、计划与文件操作一致性诊断")
def cmd_doctor() -> None:
    _execute(lambda session: doctor_service.run_doctor(session), rendering.render_doctor, read_only=True)


@app.command("recover", help="扫描并修补归档中断等可证明一致的状态（默认只扫描）")
def cmd_recover(
    prepare: bool = typer.Option(False, "--prepare", help="冻结修补范围，随后用 plan apply 确认"),
    apply: bool = typer.Option(
        False, "--apply", help="无操作时返回 noop；有修补项时请先 --prepare"
    ),
) -> None:
    _require_choice(apply, prepare, message="--prepare 与 --apply 不可混用")

    def action(session):
        if prepare:
            return recovery_service.prepare(session)
        preview = recovery_service.scan(session)
        if apply and preview["safe_count"]:
            raise UsageError("请先 recover --prepare，再以 plan apply 和摘要确认范围")
        if apply:
            return {**preview, "status": "noop", "applied": []}
        return preview

    _execute(action, rendering.render_payload, read_only=not prepare)


@app.command("backup", help="备份状态数据库（不修改原数据库）")
def cmd_backup(
    to: str = typer.Option(..., "--to", help="备份文件路径"),
) -> None:
    _execute(
        lambda session: doctor_service.backup_database(session, to),
        rendering.render_payload,
        read_only=True,
    )


@index_app.command("warm", help="建立跨进程查询缓存，不改变项目修订号")
def cmd_index_warm(
    clear: bool = typer.Option(False, "--clear", help="仅清除查询缓存"),
    incremental: bool = typer.Option(False, "--incremental", help="仅更新缺失或过期项"),
) -> None:
    from ..services import warm_cache

    _execute(lambda session: warm_cache.warm(session, clear=clear, incremental=incremental), rendering.render_payload)


@index_app.command("rebuild", help="重建项目检索索引（不改变科研状态与 revision）")
def cmd_index_rebuild() -> None:
    _execute(lambda session: index_service.rebuild(session), rendering.render_payload)


@index_app.command("stats", help="查看索引文档数、分词器与是否过期")
def cmd_index_stats() -> None:
    _execute(lambda session: index_service.stats(session), rendering.render_payload, read_only=True)


@env_app.command("collect", help="用固定探针观测环境并保存为未确认证据")
def cmd_env_collect(
    run_id: str | None = typer.Option(None, "--run"),
    module: str | None = typer.Option(None, "--module", "-m"),
    probe: list[str] | None = typer.Option(
        None, "--probe", help="platform/python/r，可重复；默认全部"
    ),
    no_r: bool = typer.Option(False, "--no-r", help="跳过 R sessionInfo 探测"),
) -> None:
    def action(session: Session):
        run = nodes_service.resolve_run(session, run_id)["id"] if run_id else None
        module_id = _module_ref(session, module)["id"] if module else None
        probes = list(probe) if probe else None
        if no_r:
            probes = [p for p in (probes or ["platform", "python", "r"]) if p != "r"]
        return environment_service.collect_environment(
            session, run_id=run, module_id=module_id, probes=probes
        )

    _execute(action, rendering.render_payload)


@env_app.command("list", help="列出已保存的环境观测")
def cmd_env_list(
    run_id: str | None = typer.Option(None, "--run"),
    module: str | None = typer.Option(None, "--module", "-m"),
) -> None:
    def action(session: Session):
        run = nodes_service.resolve_run(session, run_id)["id"] if run_id else None
        module_id = _module_ref(session, module)["id"] if module else None
        return environment_service.list_observations(
            session, run_id=run, module_id=module_id
        )

    _execute(action, rendering.render_payload, read_only=True)


@app.command("mcp", help="启动本地 stdio MCP 服务（需显式 --project）")
def cmd_mcp(
    agent: bool = typer.Option(False, "--agent", help="仅提供外部作业交接的四个工具"),
    lean: bool = typer.Option(False,"--lean", help="仅传紧凑 JSON 文本，省去重复响应"),
    context_only: bool = typer.Option(False, "--context-only", help="仅提供五个只读上下文工具"),
) -> None:
    if agent and context_only:
        raise UsageError("--agent 与 --context-only 不能同时使用")
    if not STATE.project:
        raise UsageError(
            "MCP 启动必须显式指定 --project 绝对路径",
            recovery_hint="bioflow --project /data/Project mcp",
        )
    from ..mcp.server import run_stdio

    run_stdio(Path(STATE.project).expanduser().resolve(), agent=agent, context_only=context_only, lean=lean)


def _guard_callback(fn):
    """Convert expected failures into a clean message + documented exit code."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except BioFlowError as exc:
            _print_error(exc)
            raise typer.Exit(exc.exit_code) from None
        except ValidationError as exc:
            err = UsageError("输入校验失败", details={"errors": exc.errors(include_url=False)})
            _print_error(err)
            raise typer.Exit(err.exit_code) from None

    return wrapper


def _install_error_guards(group: typer.Typer) -> None:
    for cmd in group.registered_commands:
        if cmd.callback is not None:
            cmd.callback = _guard_callback(cmd.callback)
    for sub in getattr(group, "registered_groups", []):
        instance = getattr(sub, "typer_instance", None)
        if isinstance(instance, typer.Typer):
            _install_error_guards(instance)


_install_error_guards(app)

GLOBAL_FLAGS = {"--json"}
GLOBAL_VALUE_OPTIONS = {"--project", "-p"}


def reorder_global_options(argv: list[str]) -> list[str]:
    """Let ``--project``/``-p`` and ``--json`` appear anywhere on the command line.

    Typer only accepts a callback's options before the sub-command, but both
    humans and AI clients naturally write ``bioflow status --json``. Moving the
    global options to the front is safe here because no sub-command defines an
    option with the same name and none of them accepts a free-form list that
    could legitimately contain these exact tokens.
    """
    head: list[str] = []
    rest: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in GLOBAL_FLAGS or token.startswith("--project="):
            head.append(token)
            index += 1
            continue
        if token in GLOBAL_VALUE_OPTIONS and index + 1 < len(argv):
            head.extend((token, argv[index + 1]))
            index += 2
            continue
        rest.append(token)
        index += 1
    return head + rest


def main() -> None:  # pragma: no cover - console_scripts entry
    argv = sys.argv[1:]
    reordered = reorder_global_options(argv)
    if reordered != argv:
        sys.argv = [sys.argv[0], *reordered]
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
