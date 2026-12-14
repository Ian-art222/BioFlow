"""Offline selection files grant no authority. Rebuild all actions from a fresh scan."""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Literal

import networkx as nx
from pydantic import BaseModel, ConfigDict, Field

from ..core.errors import ConflictError, SafetyError, UsageError
from ..core.ids import canonical_json, json_digest
from .local_json import read_json


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    producer: str
    consumer: str
    path: str | None


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    snapshot: str = Field(pattern=r"^[a-f0-9]{64}$")
    scope: list[str]
    modules: list[str]
    scripts: list[str]
    files: list[str]
    dependencies: list[Connection] = Field(max_length=20000)


def load_review(path: Path):
    return read_json(path, Decision)


def _digest(session, scope, report):
    # Ignore incidental changes to non-candidates such as saving the HTML itself.
    return json_digest(
        {
            "project": session.project_id if session else None,
            "scope": scope,
            "policy": report["policy_digest"],
            "modules": [[m["path"], m["registered"]] for m in report["modules"]],
            "scripts": report["scripts"],
            "actions": report["actions"],
            "conflicts": report["conflicts"],
        }
    )


def html(root, session, scope, report):
    actions = report["actions"]
    data = {
        "project": session.meta["name"] if session else root.name,
        "initialized": session is not None,
        "scope": scope,
        "snapshot": _digest(session, scope, report),
        "modules": report["modules"],
        "conflicts": report["conflicts"],
        "scripts": [{k: v for k, v in s.items() if k != "sha256"} for s in report["scripts"]],
        "actions": {
            **actions,
            "files": [{"path": f["path"], "refs": f["refs"]} for f in actions["files"]],
        },
    }
    template = (
        resources.files("bioflow.templates").joinpath("scan.html").read_text(encoding="utf-8")
    )
    return template.replace("__SCAN__", canonical_json(data).replace("<", r"\u003c"))


def select(session, scope, report, review):
    choice = Decision.model_validate(review)
    if not session or choice.scope != scope or choice.snapshot != _digest(session, scope, report):
        raise ConflictError("项目或扫描结果与审核页不同，请重新导出并核对")
    if not choice.modules:
        raise UsageError("至少选择一个模块")
    for group in (choice.scope, choice.modules, choice.scripts, choice.files, choice.dependencies):
        if len(group) != len(set(group)):
            raise UsageError("审核清单含重复项")
    actions = report["actions"]
    modules = set(choice.modules)
    scripts = set(choice.scripts)
    files = set(choice.files)
    runs = [r for r in actions["runs"] if r["module"] in modules and r["script"] in scripts]
    if modules - {m["path"] for m in report["modules"]} or scripts != {r["script"] for r in runs}:
        raise SafetyError("所选模块或脚本超出候选范围")
    lookup = {(e["producer"], e["consumer"], e["path"]): e for e in actions["dependencies"]}
    manual = {(e.producer, e.consumer) for e in choice.dependencies if e.path is None}
    if any((e.producer, e.consumer) in manual and e.path is not None for e in choice.dependencies):
        raise UsageError("同一对脚本不能同时使用人工与文件依赖")
    graph = nx.DiGraph()
    kept = set()
    edges = []
    for link in choice.dependencies:
        a, b, path = link.producer, link.consumer, link.path
        if a not in scripts or b not in scripts or a == b:
            raise SafetyError("依赖必须连接两个已勾选的不同脚本")
        if path is None:
            edges.append({**link.model_dump(), "source": "manual"})
        else:
            key = (a, b, path)
            if path not in files or key not in lookup:
                raise SafetyError("依赖与所选文件不匹配")
            kept.add(key)
            edges.append(lookup[key])
        graph.add_edge(a, b)
    if not nx.is_directed_acyclic_graph(graph):
        raise ConflictError("审核后的依赖形成循环，请核对上下游方向")
    # Removing an inferred edge also removes the consumer's input claim for this file.
    discard = {(b, path) for a, b, path in lookup.keys() - kept if a in scripts}
    chosen = []
    for item in actions["files"]:
        path = item["path"]
        if path not in scripts and path not in files:
            continue
        refs = [
            r for r in item["refs"] if r["script"] in scripts and (r["script"], path) not in discard
        ]
        if refs:
            chosen.append({**item, "refs": refs})
    if {f["path"] for f in chosen} != files | scripts or files & scripts:
        raise SafetyError("文件不属于所选脚本或已被排除")
    return {
        **report,
        "actions": {
            "modules": [p for p in actions["modules"] if p in modules],
            "runs": runs,
            "files": chosen,
            "dependencies": edges,
        },
    }
