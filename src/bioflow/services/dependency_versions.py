"""Immutable dependency corrections on a logical node, never a graph rewrite."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..core.errors import ConflictError, SafetyError, UsageError
from ..core.graph import DependencyGraph
from ..core.ids import json_digest
from . import index, nodes, plans
from .local_json import read_json


class DependencyChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    snapshot: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_run_id: str = Field(min_length=1, max_length=128)
    parents: list[str] = Field(max_length=20000)
    reason: str = Field(min_length=1, max_length=500)


def edit_snapshot(project_id, revision):
    return json_digest({"kind": "dependency_revision", "project": project_id, "revision": revision})


def review(session, path: Path, *, prepare=False):
    choice = read_json(path, DependencyChoice)
    revision = session.revision
    if choice["snapshot"] != edit_snapshot(session.project_id, revision):
        raise ConflictError("仪表盘不属于当前项目或已过期，请重新导出")
    rid = choice["source_run_id"]
    repo = session.repo
    repo.run(rid)
    requested = set(choice["parents"])
    if len(requested) != len(choice["parents"]):
        raise UsageError("上游不能重复")
    # Require complete IDs from this database, never resolve prefixes in a file.
    if requested != {r["run_id"] for r in repo.graph_nodes(ids=requested)}:
        raise UsageError("审核清单包含未知运行")
    current = _ids(_parents(repo, rid))
    return revise(
        session,
        rid,
        reason=choice["reason"],
        add=requested - current,
        remove=current - requested,
        prepare=prepare,
        expected_revision=revision,
    )


def _parents(repo, run_id):
    return sorted((r["parent_run_id"], r["role"]) for r in repo.dependencies_of(run_id))


def _ids(edges):
    return {parent for parent, _ in edges}


def _input_refs(repo, run_id):
    return [r for r in repo.refs_of_run(run_id) if r["ref_role"] == "input"]


def history(session, run_id):
    revision = session.revision
    base = nodes.resolve_run(session, run_id)
    repo = session.repo
    rows = repo.version_summaries(base["node_id"])
    parents = repo.version_parents(base["node_id"])
    changes = repo.dependency_revisions(base["node_id"])
    versions = []
    last = None
    for r in rows:
        rid = r["id"]
        change = changes.get(rid, {})
        source = change.get("source_run_id")
        before = _ids(parents.get(source or last, []))
        after = _ids(parents.get(rid, []))
        versions.append(
            {
                "run_id": rid,
                "version": r["version"],
                "source_run_id": source,
                "compared_with": source or last,
                "reason": change.get("reason"),
                "execution_status": r["execution_status"],
                "validity": r["validity"],
                "validation_status": r["validation_status"],
                "review_status": r["review_status"],
                "created_at": r["created_at"],
                "input_complete": r["input_complete"],
                "parents": [{"run_id": p, "role": role} for p, role in parents.get(rid, [])],
                "added": sorted(after - before),
                "removed": sorted(before - after),
            }
        )
        last = rid
    if session.revision != revision:
        raise ConflictError("查询版本期间项目已变化，请重新读取")
    return {"node_id": base["node_id"], "versions": versions}


def _preview(repo, *, source_run_id, add, remove, from_version, reason):
    source = repo.run(source_run_id)
    node_id = source["node_id"]
    before = _parents(repo, source_run_id)
    current = _ids(before)
    graph = DependencyGraph(repo.dependency_edges())
    downstream = graph.descendants(source_run_id)
    source_refs = repo.refs_of_run(source_run_id)
    refs = [r for r in source_refs if r["ref_role"] == "script"]
    restore_id = None
    if from_version is not None:
        if add or remove:
            raise UsageError("--from-version 不能与 --add 或 --remove 混用")
        restore_id = next(
            (r["id"] for r in repo.version_summaries(node_id) if r["version"] == from_version), None
        )
        if restore_id is None:
            raise UsageError("该节点没有指定的历史版本")
        after = _parents(repo, restore_id)
        # Restore upstream bindings, retaining this version's script and external inputs.
        refs.extend(
            r for r in source_refs if r["ref_role"] == "input" and not r["producing_run_id"]
        )
        restored_parents = _ids(after)
        refs.extend(
            r for r in _input_refs(repo, restore_id) if r["producing_run_id"] in restored_parents
        )
    else:
        if set(add) & set(remove) or len(set(add)) != len(add) or len(set(remove)) != len(remove):
            raise UsageError("上游运行重复或同时增删")
        if set(add) & current or set(remove) - current:
            raise ConflictError("不能重复添加已有上游或移除未登记的上游")
        after = sorted(
            [(p, role) for p, role in before if p not in remove] + [(p, "manual") for p in add]
        )
        refs.extend(
            r
            for r in source_refs
            if r["ref_role"] == "input" and r["producing_run_id"] not in remove
        )
        for parent in add:
            refs.extend(r for r in repo.refs_of_run(parent) if r["ref_role"] == "output")
    added = _ids(after) - current
    removed = current - _ids(after)
    if source_run_id in added or added & downstream:
        raise ConflictError("不能将原运行或其下游改为上游")
    if not reason.strip():
        raise UsageError("请说明本次依赖修正的原因")
    bindings = sorted({(r["id"], "script" if r["ref_role"] == "script" else "input") for r in refs})
    if after == before and set(bindings) == {
        (r["id"], r["ref_role"]) for r in source_refs if r["ref_role"] in {"input", "script"}
    }:
        raise UsageError("依赖没有变化")
    labels = {
        r["run_id"]: {"node": r["node"], "version": r["version"], "validity": r["validity"]}
        for r in repo.graph_nodes(ids=current | added)
    }
    parent_states = [{"run_id": p, "role": role, **labels[p]} for p, role in after]
    paths = {r["id"]: r["relpath"] for r in refs}
    return {
        "source_run_id": source_run_id,
        "source_version": source["version"],
        "node_id": node_id,
        "next_version": repo.max_version(node_id) + 1,
        "reason": reason,
        "restored_from": restore_id,
        "parents": parent_states,
        "added": sorted(added),
        "removed": sorted(removed),
        "removed_parents": [{"run_id": p, **labels[p]} for p in sorted(removed)],
        "bindings": [
            {"artifact_id": aid, "path": paths[aid], "role": role} for aid, role in bindings
        ],
        "downstream_ids": sorted(downstream),
        "note": "创建未验证版本，不复制输出或成功证据。原版本、现有下游和分支保持原样。",
    }


def revise(
    session,
    run_id,
    *,
    reason,
    add=None,
    remove=None,
    from_version=None,
    prepare=False,
    expected_revision=None,
):
    if prepare and session.interface != "cli":
        raise SafetyError("依赖修正计划仅可由本地 CLI 生成")
    revision = session.revision
    if expected_revision is not None and revision != expected_revision:
        raise ConflictError("审核期间项目已变化，请重新导出")

    def resolve(ref):
        if not ref.strip():
            raise UsageError("运行 ID 不能为空")
        return nodes.resolve_run(session, ref)["id"]

    request = {
        "source_run_id": resolve(run_id),
        "add": sorted(resolve(r) for r in add or []),
        "remove": sorted(resolve(r) for r in remove or []),
        "from_version": from_version,
        "reason": reason.strip(),
    }
    preview = _preview(session.repo, **request)
    if session.revision != revision:
        raise ConflictError("预览期间项目已变化")
    if prepare:
        return plans.prepare_plan(
            session,
            kind="dependency_revision",
            request=request,
            plan=preview,
            expected_revision=revision,
        )
    return preview


def apply_revision(session, repo, tx, plan):
    if plans.approval_blockers(plan, repo.revision()):
        raise ConflictError("依赖修正计划已变化，请重新预览")
    report = _preview(repo, **plan["request"])
    if {**report, "base_revision": plan["base_revision"]} != plan["plan"]:
        raise ConflictError("依赖或版本已变化，请重新预览")
    source = repo.run(report["source_run_id"])
    run_id = repo.insert_run(
        {
            "node_id": source["node_id"],
            "version": report["next_version"],
            "execution_status": "unknown",
            "validation_status": "unverified",
            "review_status": "exploratory",
            "validity": "unknown",
            "input_complete": False,
            "script_ref": source["script_ref"],
            "method": source["method"],
            "params": source["params"],
            "evidence": {
                "source": "dependency_revision",
                "source_run_id": source["id"],
                "plan_id": plan["id"],
            },
        }
    )
    for parent in report["parents"]:
        repo.add_dependency(parent["run_id"], run_id, role=parent["role"])
    for binding in report["bindings"]:
        repo.add_ref(run_id, binding["artifact_id"], binding["role"])
    index.refresh_run(tx, run_id)
    session.event(
        tx,
        "dependency_revised",
        target_type="run",
        target_id=run_id,
        reason=report["reason"],
        payload={
            "plan_id": plan["id"],
            "source_run_id": source["id"],
            "restored_from": report["restored_from"],
            "added": report["added"],
            "removed": report["removed"],
        },
    )
    return {"run_id": run_id, "source_run_id": source["id"], "version": report["next_version"]}
