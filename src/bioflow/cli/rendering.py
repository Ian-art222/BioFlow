"""Human-readable rendering (Rich). JSON mode never goes through this module."""

from __future__ import annotations

from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.pretty import Pretty
from rich.table import Table
from rich.text import Text
from rich.tree import Tree

console = Console()
err_console = Console(stderr=True)

STATUS_STYLE = {
    "valid": "green",
    "invalidated": "red",
    "unknown": "yellow",
    "succeeded": "green",
    "failed": "red",
    "interrupted": "yellow",
    "registered": "cyan",
    "running": "cyan",
    "accepted": "green",
    "rejected": "red",
    "exploratory": "yellow",
    "present": "green",
    "missing": "red",
    "archived": "cyan",
    "applied": "green",
    "prepared": "yellow",
    "partial": "yellow",
}


def styled(value: str) -> Text:
    return Text(value, style=STATUS_STYLE.get(value, "white"))


def render_payload(data: Any, title: str | None = None) -> None:
    if title:
        console.print(Panel(Pretty(data), title=title, border_style="cyan"))
    else:
        console.print(Pretty(data))


def render_rows(title: str, rows: list[dict[str, Any]], columns: list[tuple[str, str]]) -> None:
    if not rows:
        console.print(f"[dim]{title}：无记录[/dim]")
        return
    table = Table(title=title, header_style="bold cyan", show_lines=False)
    for _key, header in columns:
        table.add_column(header, overflow="fold")
    for row in rows:
        cells = []
        for key, _ in columns:
            value = row.get(key)
            if isinstance(value, (dict, list)):
                value = str(value)
            text = "-" if value is None else str(value)
            if key in {"validity", "execution_status", "review_status", "status", "storage_status"}:
                cells.append(styled(text))
            else:
                cells.append(text)
        table.add_row(*cells)
    console.print(table)


def render_status(data: dict[str, Any]) -> None:
    project = data.get("project", {})
    counts = data.get("counts", {})
    header = Text()
    header.append(f"{project.get('name', '')}  ", style="bold")
    header.append(f"rev {project.get('revision', '-')}  ", style="dim")
    header.append(str(project.get("root", "")), style="dim")
    console.print(Panel(header, title="BioFlow 项目", border_style="cyan"))

    summary = Table(show_header=True, header_style="bold", box=None)
    summary.add_column("模块")
    summary.add_column("节点", justify="right")
    summary.add_column("运行", justify="right")
    summary.add_column("有效", justify="right")
    summary.add_column("失效", justify="right")
    for module in data.get("modules", []):
        summary.add_row(
            f"{module['name']} [dim]({module['relpath']})[/dim]",
            str(module.get("nodes", 0)),
            str(module.get("runs", 0)),
            Text(str(module.get("valid_runs", 0)), style="green"),
            Text(str(module.get("invalidated_runs", 0)), style="red"),
        )
    if not data.get("modules"):
        summary.add_row("[dim]尚无已登记模块[/dim]", "", "", "", "")
    console.print(summary)

    console.print(
        f"节点 {counts.get('nodes', 0)} · 运行 {counts.get('runs', 0)} · "
        f"有效 {counts.get('valid_runs', 0)} · 未验证 {counts.get('unverified_runs', 0)} · "
        f"成果 {counts.get('artifacts', 0)} · 分支 {counts.get('branches', 0)}"
    )

    if data.get("branches"):
        render_rows(
            "探索分支",
            data["branches"],
            [("name", "分支"), ("status", "状态"), ("usable", "可用"), ("tips", "末端运行数")],
        )
    documents = data.get("documents", {})
    if documents:
        lines = []
        for kind, label in (("progress", "进度"), ("parameters", "参数")):
            info = documents.get(kind) or {}
            state = "存在" if info.get("exists") else "缺失"
            upd = info.get("last_bioflow_update") or "未由 BioFlow 更新"
            lines.append(f"{label}: {info.get('path')} [{state}] · {upd}")
        console.print(Panel("\n".join(lines), title="正式文档", border_style="dim"))

    for warning in data.get("warnings", []):
        console.print(f"[yellow]! {warning.get('message')}[/yellow]")


def render_graph(data: dict[str, Any]) -> None:
    nodes = data.get("nodes", [])
    if not nodes:
        console.print("[dim]没有可展示的依赖图[/dim]")
        return
    tree = Tree("[bold]依赖图[/bold]（共享节点以 * 标注）")
    roots = data.get("roots") or []
    children_map: dict[str, list[dict[str, Any]]] = {}
    for edge in data.get("edges", []):
        children_map.setdefault(edge["parent"], []).append(edge)

    def label(node_id: str) -> str:
        node = next((n for n in nodes if n["run_id"] == node_id), None)
        if not node:
            return node_id[:8]
        mark = "*" if node.get("shared") else ""
        return (
            f"{node.get('node')} v{node.get('version')} "
            f"[{node.get('validity')}] {node.get('run_id', '')[:8]}{mark}"
        )

    def build(parent: str, branch: Tree, seen: set[str]) -> None:
        for edge in children_map.get(parent, []):
            child_id = edge["child"]
            child = branch.add(label(child_id))
            if child_id in seen:
                child.add("[dim](已展开)[/dim]")
                continue
            seen.add(child_id)
            build(child_id, child, seen)

    for root in roots:
        branch = tree.add(label(root))
        build(root, branch, {root})
    console.print(tree)
    console.print("[dim]* 表示被多个下游共享的节点，不是真正的独立树[/dim]")


def render_validation(data: dict[str, Any]) -> None:
    rows = data.get("checks", [])
    table = Table(title="规范校验", header_style="bold")
    table.add_column("检查项")
    table.add_column("目标", overflow="fold")
    table.add_column("结果")
    table.add_column("说明", overflow="fold")
    for row in rows:
        status = row["status"]
        style = {
            "pass": "green",
            "fail": "red",
            "warning": "yellow",
            "manual": "magenta",
            "not_applicable": "dim",
        }.get(status, "white")
        table.add_row(
            row["check_id"],
            row["target"],
            Text(status, style=style),
            row["message"],
        )
    console.print(table)
    console.print(f"[dim]{data.get('note', '')}[/dim]")


def render_diff(diff: str) -> None:
    if not diff.strip():
        console.print("[dim]无差异[/dim]")
        return
    for line in diff.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            console.print(f"[bold]{line}[/bold]")
        elif line.startswith("+"):
            console.print(f"[green]{line}[/green]")
        elif line.startswith("-"):
            console.print(f"[red]{line}[/red]")
        elif line.startswith("@@"):
            console.print(f"[cyan]{line}[/cyan]")
        else:
            console.print(line)


def render_doctor(data: dict[str, Any]) -> None:
    status = "[green]OK[/green]" if data.get("ok") else "[red]发现问题[/red]"
    console.print(Panel(status, title="BioFlow doctor", border_style="cyan"))
    for error in data.get("errors", []):
        console.print(f"[red]x {error}[/red]")
    for warning in data.get("warnings", []):
        console.print(f"[yellow]! {warning}[/yellow]")
    recovery = data.get("details", {}).get("plans", {}).get("recovery", [])
    if recovery:
        render_rows(
            "文件操作恢复建议",
            recovery,
            [("plan_id", "计划"), ("old_relpath", "原路径"), ("action", "建议"), ("hint", "说明")],
        )
    if data.get("ok") and not data.get("warnings"):
        console.print("[green]未发现问题[/green]")


def render_scan(data: dict[str, Any]) -> None:
    if "changes" in data:
        labels = {
            "added": "未登记",
            "modified": "已修改",
            "moved": "疑似移动",
            "missing": "缺失",
            "restored": "重新出现",
        }
        for item in data["changes"]:
            source = f"{item['previous_path']} → " if "previous_path" in item else ""
            console.print(Text(f"{labels[item['status']]}  {source}{item['path']}"))
        console.print(f"共 {len(data['changes'])} 项差异，登记记录未改动。")
        return
    report = data.get("plan", data)
    actions = report["actions"]
    console.print("[bold]项目扫描[/bold]   静态线索，执行状态与依赖完整性均待核实")
    pending = set(actions["modules"])
    modules = Table("模块", "状态", "脚本", "图", "表", "结果", "其他")
    for m in report["modules"]:
        modules.add_row(
            Text(m["path"]),
            "已登记" if m["registered"] else "拟登记" if m["path"] in pending else "未选",
            *(str(m["counts"].get(k, 0)) for k in ("script", "figure", "table", "result", "other")),
        )
    console.print(modules)
    selected = {r["script"] for r in actions["runs"]}
    registered_refs = {
        (user["script"], file["path"], user["role"])
        for file in actions["files"]
        for user in file["refs"]
    }
    for s in report["scripts"]:
        status = s.get("skipped") or (
            "已登记" if s["registered"] else "拟登记" if s["path"] in selected else "候选"
        )
        console.print(Text(f"{s['path']}  ({status})", style="bold"))
        for r in s["references"] + s["unresolved"]:
            role = {"input": "输入", "output": "输出", "unknown": "待核对"}[r["role"]]
            selected_ref = (s["path"], r.get("path"), r["role"]) in registered_refs
            note = " · 拟登记" if selected_ref else " · 跳过" if s["path"] in selected else ""
            console.print(Text(f"  L{r['line']} {role}  {r.get('path') or r['reason']}{note}"))
    planned = {(e["path"], e["consumer"]) for e in actions["dependencies"]}
    for e in report["dependencies"]:
        label = "拟登记" if (e["path"], e["consumer"]) in planned else "候选"
        console.print(
            Text(
                f"{label}  {e['producer']}:{e['output_line']} → {e['consumer']}:{e['input_line']}  {e['path']}",
                style="cyan",
            )
        )
    for edge in actions["dependencies"]:
        if edge.get("source") == "manual":
            console.print(Text(f"人工补充  {edge['producer']} → {edge['consumer']}", style="cyan"))
    for c in report["conflicts"]:
        console.print(Text(f"跳过  {c['reason']}  {c['path']}", style="yellow"))
    console.print(
        f"拟新增 {len(actions['modules'])} 个模块、{len(actions['runs'])} 条未验证运行、{len(actions['files'])} 个受保护文件引用"
    )
    if "digest" in data:
        console.print("核对计划全文后可在项目根目录执行", style="bold")
        console.print(f"bioflow plan apply {data['id']} --digest {data['digest']}", soft_wrap=True)
    elif not report["initialized"]:
        console.print("目录尚未初始化，登记前请先执行 bioflow init。")
    else:
        console.print("预览未写入。用 --module 或 --review 确定登记范围，加 --prepare 生成计划。")


def render_impact(data: dict[str, Any]) -> None:
    console.print(Text(data["note"]))
    counts = data["counts"]
    console.print(
        f"变化 {counts['files']} 项 · 直接关联 {counts['direct']} 条运行 · 下游 {counts['downstream']} 条 · 涉及 {counts['branches']} 个分支"
    )
    render_scan({"changes": data["files"]})
    for row in data["runs"]:
        rid = row["run_id"]
        via = data["via"][rid]
        source = f"经 {via[:8]}" if via else "直接关联"
        console.print(Text(f"{source}  {row['module']} / {row['node']} v{row['version']}  {rid}"))
    for row in data.get("claims", []):
        console.print(Text(f"需复核陈述 {row['version_id']} · 关联证据 {len(row['affected'])} 条 · 其他独立来源 {len(row['independent_support'])} 条"))
    for branch in data["branches"]:
        console.print(Text(f"涉及分支  {branch['name']}"))


def render_dashboard(data: dict[str, Any]) -> None:
    counts = data["counts"]
    console.print(
        Text(f"{data['project']['name']}   修订 {data['project']['revision']}", style="bold")
    )
    console.print(
        f"{counts['modules']} 个模块 · {counts['runs']} 条运行 · {counts['branches']} 个分支 · {data['pending_plans']} 份待确认计划"
    )
    table = Table("模块", "运行", "有效", "失效", "可能受影响")
    for row in data["modules"]:
        table.add_row(
            Text(row["name"]),
            *(str(row[key]) for key in ("runs", "valid_runs", "invalidated_runs", "affected")),
        )
    console.print(table)
    docs = data["documents"]
    console.print(
        f"进度文档 {docs['progress']['integrity']} · 参数文档 {docs['parameters']['integrity']}"
    )
    console.print(
        f"文件变化 {data['impact_counts']['files']} 项 · 依赖修正 {data['revision_count']} 次"
    )
    for warning in data["warnings"]:
        console.print(Text(warning["message"], style="yellow"))
    console.print(
        "使用 bioflow impact 追溯文件变化，或用 bioflow dashboard --format html 导出交互页。"
    )


def render_dependency_revision(data: dict[str, Any]) -> None:
    report = data.get("plan", data)
    console.print(
        Text(
            f"依赖修正   v{report['source_version']} → v{report['next_version']}   {report['reason']}",
            style="bold",
        )
    )
    added = set(report["added"])
    for parent in report["parents"] + report["removed_parents"]:
        action = "移除" if "role" not in parent else "添加" if parent["run_id"] in added else "保留"
        console.print(
            Text(
                f"{action}  {parent['node']} v{parent['version']}  {parent['validity']}  {parent['run_id']}"
            )
        )
    for binding in report["bindings"]:
        console.print(Text(f"  {binding['role']}  {binding['path']}"))
    console.print(f"仍引用原版本的下游共 {len(report['downstream_ids'])} 条。")
    console.print(Text(report["note"], style="yellow"))
    if "digest" in data:
        console.print(f"bioflow plan apply {data['id']} --digest {data['digest']}", soft_wrap=True)
    else:
        console.print("预览未写入。加 --prepare 生成计划。")


def render_dependency_history(data: dict[str, Any]) -> None:
    for row in data["versions"]:
        console.print(
            Text(
                f"v{row['version']}  {row['run_id']}   {row['execution_status']} / {row['validity']}",
                style="bold",
            )
        )
        if row["source_run_id"]:
            console.print(Text(f"修正自 {row['source_run_id']}  {row['reason']}"))
        for parent in row["parents"]:
            action = "新增" if parent["run_id"] in row["added"] else "保留"
            console.print(Text(f"  {action}  {parent['run_id']}  {parent['role']}"))
        for rid in row["removed"]:
            console.print(Text(f"  移除  {rid}"))


def render_health(data: dict[str, Any]) -> None:
    labels = {"error": "错误", "warning": "提醒", "info": "提示", "ok": "未发现问题"}
    console.print(
        Text(
            f"项目健康检查 · {labels[data['status']]}   共 {data['total']} 项，符合筛选 {data['matched']} 项",
            style="bold",
        )
    )
    for issue in data["issues"]:
        where = issue.get("path") or issue.get("run_id") or issue.get("plan_id", "")
        console.print(Text(f"{labels[issue['severity']]}  {issue['message']}  {where}"))
        if issue.get("parent_id"):
            console.print(Text(f"上游  {issue['parent_id']}"))
        console.print(Text("  " + issue["hint"], style="dim"))
    if data["next_offset"] is not None:
        console.print(f"按相同条件继续查看，添加 --offset {data['next_offset']}")


def render_handoff(data: dict[str, Any]) -> None:
    cp = data["checkpoint"]
    console.print(
        Text(
            f"{data['project']['name']} · 交接摘要 · 修订 {data['project']['revision']}",
            style="bold",
        )
    )
    if cp:
        console.print(Text(f"会话 {cp['session_key']}  {cp['task']}（未确认）"))
        if cp.get("branch_status"):
            console.print(Text(f"检查点分支状态  {cp['branch_status']}"))
        for field, title in (
            ("completed_steps", "已完成"),
            ("open_errors", "未解决"),
            ("next_steps", "下一步"),
        ):
            for value in cp[field]:
                console.print(Text(f"{title}  {value}"))
    else:
        console.print("没有检查点，列出当前未完成运行。")
    delta = data["changes_since"]
    if delta:
        console.print(Text(f"自修订 {delta['revision']} 起的项目事件  " + str(delta["actions"])))
    for row in data["focus"]:
        if row.get("missing"):
            console.print(Text("运行不存在 " + row["run_id"]))
            continue
        flag = "需复查" if row["needs_review"] else "可用"
        console.print(
            Text(
                f"{row['node']} v{row['version']}  {row['execution_status']} / {row['validity']}  {flag}  {row['run_id']}"
            )
        )
        if row.get("impact_path"):
            label = "上游文件变化" if row["file_impact"] == "downstream" else "关联文件变化"
            console.print(Text(f"  {label}  {row['impact_path']}"))
        if row["newer_run_id"]:
            console.print(Text("  已有更新版本 " + row["newer_run_id"]))
        if row.get("latest_job"):
            console.print(
                Text(f"  最新作业观测 {row['latest_job']['job_id']}  {row['latest_job']['status']}")
            )
    for artifact in data["artifacts"]:
        label = "生成运行需复核" if artifact.get("review_reasons") else "可用"
        console.print(
            Text(
                f"{artifact.get('relpath', artifact['artifact_id'])}  {artifact.get('unavailable_reason') or label}"
            )
        )
    console.print(
        f"项目健康问题 {data['health']['total']} 项 · 文件变化可能影响 {data['impact_counts']['affected']} 条运行"
    )
    for issue in data["priorities"]:
        console.print(
            Text(
                f"{issue['message']}  {issue.get('path') or issue.get('run_id') or issue.get('plan_id', '')}"
            )
        )
    if data["truncated"]:
        console.print("部分内容已省略。用 health 或 checkpoint show 核对详情。")
    console.print(Text(data["note"], style="dim"))


def render_versions(data: dict[str, Any]) -> None:
    rows = []
    for version in data["versions"]:
        state = "当前" if version["current"] else "历史" if version.get("selected") else "候选"
        rows.append({
            **version,
            "title": f"{version['module']} / {version['name']} V{version['version']}",
            "state": state,
            "count": f"{version['archived']}/{len(version['files'])}",
        })
    render_rows("成果版本", rows, [
        ("title", "成果"), ("state", "选择"), ("reason", "改动"),
        ("count", "回收/总数"), ("run_id", "运行 ID"),
    ])
    if data["other"]:
        render_rows("其他回收文件", data["other"], [
            ("relpath", "原路径"), ("archived_at", "归档时间"), ("id", "成果 ID"),
        ])
