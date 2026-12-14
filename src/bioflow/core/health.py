"""Deterministic findings on the registered graph. No filesystem or state writes."""

from __future__ import annotations

from collections import Counter

import networkx as nx

SEVERITIES = ("error", "warning", "info")
FILE_CHECKS = {
    "missing": ("error", "登记文件缺失", "核对原路径和存储状态，检查对下游的影响。"),
    "modified": ("warning", "文件指纹变化", "核对文件版本和直接引用运行。"),
    "moved": ("warning", "文件疑似移动", "对照移动前后的路径，确认文件身份。"),
    "restored": ("info", "缺失文件重新出现", "确认内容和登记指纹一致。"),
}


def graph_issues(nodes, edges, unlinked_inputs, interrupted_plans, *, verified_dag=False):
    index = {n["run_id"]: n for n in nodes}
    issues = []

    def add(severity, code, message, hint, **fields):
        issues.append(
            {"severity": severity, "code": code, "message": message, "hint": hint, **fields}
        )

    graph = None if verified_dag else nx.DiGraph()
    for parent, child in edges:
        if parent not in index or child not in index:
            add(
                "error",
                "dangling_dependency",
                "依赖两端的运行记录不完整",
                "请用 doctor 检查外键和备份。",
                run_id=child,
                parent_id=parent,
            )
            continue
        if graph is not None:
            graph.add_edge(parent, child)
        before, after = index[parent], index[child]
        if after["validity"] == "invalidated":
            continue
        if (
            before["validity"] == "invalidated"
            or before["review_status"] == "rejected"
            or before["execution_status"] in {"failed", "interrupted"}
        ):
            add(
                "error",
                "unusable_parent",
                "上游已失效、被拒绝或执行失败",
                "核对输入版本及需要复查的下游。",
                run_id=child,
                parent_id=parent,
            )
        elif after["validity"] == "valid" and (
            before["validity"] != "valid" or before["execution_status"] != "succeeded"
        ):
            add(
                "warning",
                "unverified_parent",
                "有效运行仍引用未验证上游",
                "请核对上游证据。",
                run_id=child,
                parent_id=parent,
            )
    for group in nx.strongly_connected_components(graph) if graph is not None else ():
        rid = min(group)
        if len(group) > 1 or graph.has_edge(rid, rid):
            add(
                "error",
                "dependency_cycle",
                f"依赖成环，涉及 {len(group)} 条运行",
                "请核查该组运行的依赖登记和数据库备份。",
                run_id=rid,
                size=len(group),
            )
    for item in unlinked_inputs:
        add(
            "error",
            "unlinked_input",
            "输入文件的生产运行未关联",
            "核对输入来源，再决定是否补充上游。",
            **item,
        )
    for rid, run in index.items():
        status = run["execution_status"]
        if status in {"registered", "running"}:
            add(
                "warning",
                "unfinished_run",
                "运行尚未登记结束",
                "核对作业最后观测和结束证据。",
                run_id=rid,
            )
        if status in {"failed", "interrupted"}:
            add("warning", "failed_run", "运行失败或中断", "核对运行记录和错误信息。", run_id=rid)
        if not run["input_complete"]:
            add(
                "warning",
                "input_incomplete",
                "输入清单不完整",
                "请核对遗漏的文件或依赖。",
                run_id=rid,
            )
    for plan in interrupted_plans:
        add(
            "error",
            "interrupted_plan",
            "操作计划未正常结束",
            "运行 bioflow doctor 查看恢复建议。",
            plan_id=plan,
        )
    return issues


def assess(graph_findings, changes, documents):
    issues = list(graph_findings)

    def add(severity, code, message, hint, **fields):
        issues.append(
            {"severity": severity, "code": code, "message": message, "hint": hint, **fields}
        )

    for item in changes:
        status = item["status"]
        if status in FILE_CHECKS:
            severity, message, hint = FILE_CHECKS[status]
            add(severity, "file_" + status, message, hint, path=item["path"])
    for kind in ("progress", "parameters"):
        doc = documents[kind]
        if doc.get("stale") or doc["integrity"] in {"oversize", "unsafe", "unreadable"}:
            add(
                "warning",
                "document_stale",
                "正式文档需要核对",
                "检查文档完整性和待更新模块，保留外部编辑。",
                document=kind,
                path=doc["path"],
            )
    issues.sort(
        key=lambda i: (
            SEVERITIES.index(i["severity"]),
            i["code"],
            i.get("path", ""),
            i.get("run_id", ""),
            i.get("parent_id", ""),
        )
    )
    return {
        "status": issues[0]["severity"] if issues else "ok",
        "total": len(issues),
        "by_code": dict(Counter(i["code"] for i in issues)),
        "by_severity": dict(Counter(i["severity"] for i in issues)),
        "issues": issues,
    }
