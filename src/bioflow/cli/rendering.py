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
