"""Nodes, immutable run versions, dependency registration and cascade invalidation."""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable
from typing import Any

from ..core.errors import ConflictError, NotFoundError, SafetyError, UsageError
from ..core.graph import DependencyGraph
from ..core.ids import json_digest, new_id, now_iso
from ..core.models import (
    CheckpointSpec,
    ExecutionStatus,
    FinishSpec,
    HandoffFinish,
    HandoffStart,
    InputRef,
    RunSpec,
    Validity,
)
from ..core.paths import normalize_relpath
from ..core.state_rules import ensure_execution_transition, ensure_exit_code_consistent
from ..runtime import Session
from ..storage.database import WriteTx
from ..storage.repositories import Repository
from .artifacts import artifact_availability, record_artifact
from .eligibility import assess_runs, script_issue
from .modules import resolve_module
from .reachability import closure


# --------------------------------------------------------------------------- #
# Nodes
# --------------------------------------------------------------------------- #
def create_node(
    session: Session,
    *,
    module_id: str,
    logical_name: str,
    method_type: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    repo = session.repo
    repo.module(module_id)
    name = logical_name.strip()
    if not name:
        raise UsageError("节点名称不能为空")
    existing = repo.node_by_name(module_id, name)
    if existing:
        if method_type and existing["method_type"] != method_type:
            raise ConflictError(
                "同名节点已存在且方法类型不同",
                details={"node": existing, "requested_method_type": method_type},
                recovery_hint="请使用不同的逻辑名称，或去掉 --method-type",
            )
        return {"node": existing, "already_exists": True}
    if dry_run:
        return {
            "dry_run": True,
            "would_create": {"module_id": module_id, "logical_name": name, "method_type": method_type},
        }
    with session.write() as tx:
        repo = Repository(tx.conn)
        node_id = repo.insert_node(
            module_id=module_id, logical_name=name, method_type=method_type
        )
        session.event(
            tx,
            "node_created",
            target_type="node",
            target_id=node_id,
            payload={"module_id": module_id, "logical_name": name},
        )
        node = repo.node(node_id)
    return {"node": node, "already_exists": False}


def list_nodes(session: Session, module_id: str | None = None) -> list[dict[str, Any]]:
    repo = session.repo
    return [_summarize_node(repo, node) for node in repo.nodes(module_id)]


def _summarize_node(repo: Repository, node: dict[str, Any]) -> dict[str, Any]:
    runs = repo.runs(node_id=node["id"])
    return {
        **node,
        "runs": len(runs),
        "latest_version": max((run["version"] for run in runs), default=0),
    }


def find_nodes(
    session: Session, *, query: str | None = None, module: str | None = None, limit: int = 20
) -> dict[str, Any]:
    if not 1 <= limit <= 100:
        raise UsageError("节点查询的 limit 必须介于 1 和 100")
    repo = session.repo
    module_id = resolve_module(session, module)["id"] if module is not None else None
    modules = {row["id"]: row for row in repo.modules()}
    term = (query or "").strip().casefold()
    matches = []
    for node in repo.nodes(module_id):
        name = node["logical_name"].casefold()
        method = (node["method_type"] or "").casefold()
        node_id = node["id"].casefold()
        if term and not (node_id.startswith(term) or term in name or term in method):
            continue
        exact = term in (name, node_id)
        module_path = modules[node["module_id"]]["relpath"]
        matches.append((not exact, name, module_path, node_id, node))
    matches.sort(key=lambda match: match[:4])
    result = []
    for _, _, module_path, _, node in matches[:limit]:
        result.append({
            **_summarize_node(repo, node),
            "module_name": modules[node["module_id"]]["name"],
            "module_relpath": module_path,
        })
    return {"nodes": result, "total": len(matches), "truncated": len(matches) > limit}


# --------------------------------------------------------------------------- #
# Run registration
# --------------------------------------------------------------------------- #
def _resolve_input(
    session: Session,
    repo: Repository,
    ref: InputRef,
) -> dict[str, Any]:
    """Resolve one declared input.

    Returns the upstream run (if the producer is registered), the artifacts to
    reference, messages, whether the dependency is complete, and the path of an
    external file that still has to be registered inside the write transaction.
    """
    resolved: dict[str, Any] = {
        "parent_id": None,
        "artifacts": [],
        "warnings": [],
        "notes": [],
        "complete": True,
        "external_relpath": None,
    }
    warnings: list[str] = resolved["warnings"]
    parent_id: str | None = None
    artifacts: list[dict[str, Any]] = resolved["artifacts"]
    if ref.run_id:
        parent = repo.run(ref.run_id)
        parent_id = parent["id"]
        # all registered outputs of the upstream run are inputs of this run
        artifacts.extend(a for a in repo.refs_of_run(parent_id) if a["ref_role"] == "output")
    if ref.artifact_id:
        artifact = repo.artifact(ref.artifact_id)
        if artifact["producing_run_id"] and not parent_id:
            parent_id = artifact["producing_run_id"]
        elif artifact["producing_run_id"] is None:
            resolved["notes"].append(
                f"输入 {artifact['relpath']} 没有登记的生成运行，来源标记为 external"
            )
        if artifact["id"] not in {a["id"] for a in artifacts}:
            artifacts.append(artifact)
    if ref.relpath and artifacts:
        norm = normalize_relpath(ref.relpath)
        if not any(
            item["relpath"] == norm and (not ref.artifact_id or item["id"] == ref.artifact_id)
            for item in artifacts
        ):
            raise ConflictError("输入路径与指定的运行或成果不一致")
    if ref.relpath and not artifacts:
        norm = normalize_relpath(ref.relpath)
        candidates = [a for a in repo.artifacts(relpath=norm) if a["storage_status"] == "present"]
        if candidates:
            artifact = candidates[-1]
            artifacts.append(artifact)
            if artifact["producing_run_id"]:
                parent_id = parent_id or artifact["producing_run_id"]
            else:
                resolved["notes"].append(
                    f"输入 {norm} 没有登记的生成运行，来源标记为 external"
                )
        else:
            path = session.root / norm
            if path.exists() and path.is_file():
                resolved["external_relpath"] = norm
                if session.bundle.is_protected(norm):
                    # raw data / reference resources legitimately have no producing run
                    resolved["notes"].append(
                        f"输入 {norm} 位于受保护目录，登记为外部输入（原始数据/参考资源）"
                    )
                else:
                    warnings.append(
                        f"输入 {norm} 未登记且没有生成运行，依赖不完整（已登记为 external 输入）"
                    )
                    resolved["complete"] = False
            else:
                warnings.append(f"输入 {norm} 未登记且文件不存在，依赖不完整")
                resolved["complete"] = False
    if ref.artifact_id and ref.run_id:
        artifact = next((a for a in artifacts if a["id"] == ref.artifact_id), None)
        if artifact and artifact["producing_run_id"] not in (None, ref.run_id):
            raise ConflictError(
                "输入 artifact 的生成运行与声明的 run_id 不一致",
                details={
                    "artifact_id": artifact["id"],
                    "artifact_producing_run": artifact["producing_run_id"],
                    "declared_run": ref.run_id,
                },
            )
    resolved["parent_id"] = parent_id
    return resolved


def _apply_run_request(
    session: Session,
    operation: str,
    target_id: str,
    spec: RunSpec | FinishSpec,
    apply: Callable[[WriteTx], dict[str, Any]],
) -> dict[str, Any]:
    key = spec.idempotency_key
    with session.write() as tx:
        if key is None:
            return apply(tx)
        repo = Repository(tx.conn)
        digest = json_digest([target_id, spec.model_dump(mode="json", exclude={"idempotency_key"})])
        request = repo.run_request(operation, key)
        if request is not None:
            if request["digest"] != digest:
                raise ConflictError(
                    "幂等键已用于不同的运行请求",
                    details={"operation": operation, "run_id": request["run_id"]},
                    recovery_hint="重试时使用相同参数；新请求使用新键",
                )
            receipt = request["receipt"]
            receipt["run"] = repo.run(request["run_id"])
            if "job" in receipt:
                job = receipt["job"]
                receipt["job"] = repo.external_job(request["run_id"], job["scheduler"], job["job_id"])
                receipt["observation_result"] = "replayed"
            if "output_ids" in receipt:
                receipt["outputs"] = [
                    repo.artifact(artifact_id) for artifact_id in receipt.pop("output_ids")
                ]
            tx.unchanged = True
            return {**receipt, "replayed": True}

        result = apply(tx)
        receipt = {name: value for name, value in result.items() if name not in {"run", "outputs"}}
        if "outputs" in result:
            receipt["output_ids"] = [artifact["id"] for artifact in result["outputs"]]
        repo.insert_run_request(operation, key, digest, result["run"]["id"], receipt)
        return result


def register_run(session: Session, node_id: str, spec: RunSpec) -> dict[str, Any]:
    return _apply_run_request(
        session, "register", node_id, spec, lambda tx: _register_run(session, tx, node_id, spec)
    )


def finish_run(session: Session, run_id: str, spec: FinishSpec) -> dict[str, Any]:
    result = _apply_run_request(
        session, "finish", run_id, spec, lambda tx: _finish_run(session, tx, run_id, spec)
    )
    if result["run"]["execution_status"] == "succeeded" and any(
        a["kind"] == "figure" and a["storage_status"] == "present"
        and a["fingerprint"].get("sha256") for a in result["outputs"]
    ):
        from .versions import finish_hint

        result["version_hint"] = finish_hint(session, result["run"])
    return result


def _register_run(session: Session, tx: WriteTx, node_id: str, spec: RunSpec) -> dict[str, Any]:
    repo = Repository(tx.conn)
    node = repo.node(node_id)
    module = repo.module(node["module_id"])

    run_id = new_id()
    version = repo.max_version(node_id) + 1
    # A fresh sink has no outgoing paths. All incoming edges are resolved in
    # this same write transaction, so no existing edge can close a cycle.
    if repo.find_run(run_id) or version <= 0:
        raise ConflictError("新运行 ID 已存在或版本序列异常")
    graph = (
        DependencyGraph(repo.dependency_edges())
        if os.getenv("BIOFLOW_GRAPH_FAST") == "0" else None
    )

    warnings: list[str] = []
    notes: list[str] = []
    edges: list[tuple[str, str]] = []
    input_artifacts: list[dict[str, Any]] = []
    external_inputs: list[str] = []
    input_complete = bool(spec.input_complete)

    for ref in spec.inputs:
        if not ref.required:
            raise UsageError("当前版本无法持久化可选输入 required=false，请只登记必需依赖")
        resolved = _resolve_input(session, repo, ref)
        warnings.extend(resolved["warnings"])
        notes.extend(resolved["notes"])
        parent_id = resolved["parent_id"]
        artifacts = resolved["artifacts"]
        if not resolved["complete"]:
            input_complete = False
        if resolved["external_relpath"]:
            external_inputs.append(resolved["external_relpath"])
        if parent_id is None and not artifacts and not resolved["external_relpath"]:
            input_complete = False
            continue
        if parent_id:
            parent_run = repo.run(parent_id)
            if (
                parent_id == run_id
                or parent_run["version"] <= 0
                or (parent_run["node_id"] == node_id and parent_run["version"] >= version)
            ):
                raise ConflictError("输入运行版本无效或指向自身")
            if graph is not None:
                graph.add_edge(parent_id, run_id)
            if parent_run["validity"] == Validity.INVALIDATED.value:
                warnings.append(
                    f"上游运行 {parent_id[:8]} 已失效，本运行将无法自动成为有效结果"
                )
            edges.append((parent_id, ref.role))
        for artifact in artifacts:
            if artifact["id"] in {a["id"] for a in input_artifacts}:
                continue
            input_artifacts.append(artifact)
            on_disk = (session.root / artifact["relpath"]).is_file()
            if artifact["storage_status"] != "present" or not on_disk:
                warnings.append(f"输入文件缺失: {artifact['relpath']}")
                input_complete = False

    script_ref = spec.script.path if spec.script else None
    if spec.script and not script_ref:
        raise UsageError("脚本路径不能为空")
    if script_ref:
        try:
            script_ref = normalize_relpath(script_ref)
        except Exception as exc:  # noqa: BLE001 - converted to user-facing error
            raise UsageError("脚本路径必须是项目内相对路径", details={"script": script_ref}) from exc

    if not spec.inputs and not spec.input_complete:
        warnings.append("未登记输入且 input_complete=false，本运行不会被自动视为有效")

    repo.insert_run(
        {
            "id": run_id,
            "node_id": node_id,
            "version": version,
            "execution_status": ExecutionStatus.REGISTERED.value,
            "validation_status": "unverified",
            "review_status": "exploratory",
            "validity": Validity.UNKNOWN.value,
            "script_ref": script_ref,
            "method": spec.method,
            "params": spec.parameters,
            "env": spec.environment,
            "command": spec.command,
            "input_complete": input_complete,
            "started_at": now_iso(),
            "evidence": spec.evidence,
            "created_at": now_iso(),
        }
    )
    for parent_id, role in edges:
        repo.add_dependency(parent_id, run_id, role)
    for artifact in input_artifacts:
        repo.add_ref(run_id, artifact["id"], "input")
    for relpath in external_inputs:
        # registered inside the same transaction so a failed registration leaves no orphan
        external = record_artifact(
            repo,
            root=session.root,
            bundle=session.bundle,
            relpath=relpath,
            kind="input",
            ownership="external",
            producing_run_id=None,
        )
        repo.add_ref(run_id, external["id"], "input")
    if script_ref:
        if spec.script.artifact_id is not None:
            script_artifact = repo.artifact(spec.script.artifact_id)
            if (
                script_artifact["kind"] != "script"
                or script_artifact["relpath"] != script_ref
                or artifact_availability(session.root, script_artifact)[1] is not None
            ):
                raise ConflictError("脚本 ID 与路径、类型或当前文件身份不一致")
        else:
            script_artifact = record_artifact(
                repo,
                root=session.root,
                bundle=session.bundle,
                relpath=script_ref,
                kind="script",
                ownership="shared",
                producing_run_id=None,
            )
        repo.add_ref(run_id, script_artifact["id"], "script")
    session.event(
        tx,
        "run_registered",
        target_type="run",
        target_id=run_id,
        payload={
            "node_id": node_id,
            "module_id": module["id"],
            "version": version,
            "method": spec.method,
            "input_complete": input_complete,
            "parents": [e[0] for e in edges],
            "external_inputs": external_inputs,
            "script": script_ref,
        },
    )
    run = repo.run(run_id)
    from . import index as index_service

    index_service.refresh_run(tx, run_id)

    return {"run": run, "node": node, "warnings": warnings, "notes": notes}


def _finish_run(session: Session, tx: WriteTx, run_id: str, spec: FinishSpec) -> dict[str, Any]:
    repo = Repository(tx.conn)
    run = repo.run(run_id)
    node = repo.node(run["node_id"])
    ensure_execution_transition(run["execution_status"], spec.execution_status, run_id)

    evidence = {**run["evidence"], **spec.evidence}
    if spec.exit_code is not None:
        evidence["exit_code"] = spec.exit_code
    if spec.note:
        evidence["note"] = spec.note
    ensure_exit_code_consistent(spec.execution_status, evidence.get("exit_code"))

    warnings: list[str] = []
    outputs: list[dict[str, Any]] = []
    parameter_events: list[dict[str, Any]] = []

    actual_params = spec.parameters if spec.parameters is not None else None
    env_update = spec.environment or {}

    for output in spec.outputs:
        artifact = record_artifact(
            repo,
            root=session.root,
            bundle=session.bundle,
            relpath=output.relpath,
            kind=output.kind.value,
            ownership="owned",
            protected=output.protected,
            producing_run_id=run_id,
            require_exists=False,
        )
        repo.add_ref(run_id, artifact["id"], "output")
        outputs.append(artifact)
        if artifact["storage_status"] != "present":
            warnings.append(f"输出文件缺失: {artifact['relpath']}")

    validity, reasons = _compute_validity(repo, session, run, outputs, spec)
    if run["script_ref"]:
        scripts = [a for a in repo.refs_of_run(run_id) if a["ref_role"] == "script"]
        availability = {a["id"]: artifact_availability(session.root, a) for a in scripts}
        problem = script_issue(run, scripts, availability)
        if problem:
            evidence["script_version_unproven"] = problem
            warnings.append(f"脚本版本证据不足（{problem}），无法确认实际执行版本，须复核")

    params = run["params"]
    if actual_params is not None and actual_params != run["params"]:
        for key in sorted(set(run["params"]) | set(actual_params)):
            old, new = run["params"].get(key), actual_params.get(key)
            if old != new:
                repo.insert_parameter_event(
                    {
                        "run_id": run_id,
                        "module_id": node["module_id"],
                        "key": key,
                        "old_value": old,
                        "new_value": new,
                        "evidence": {"source": "run_finish", "run_id": run_id},
                        "confirmed": False,
                    }
                )
                parameter_events.append({"key": key, "old": old, "new": new})
        params = actual_params
        warnings.append("实际参数与登记时不同，已记录参数审计事件（未确认）")

    repo.update_run(
        run_id,
        execution_status=spec.execution_status,
        validity=validity,
        ended_at=spec.ended_at or now_iso(),
        evidence=evidence,
        env={**run["env"], **env_update},
        params=params,
        input_complete=run["input_complete"],
    )
    session.event(
        tx,
        "run_finished",
        target_type="run",
        target_id=run_id,
        payload={
            "execution_status": spec.execution_status,
            "validity": validity,
            "validity_reasons": reasons,
            "outputs": [o["relpath"] for o in outputs],
            "parameter_changes": parameter_events,
        },
    )
    run = repo.run(run_id)
    from . import index as index_service

    index_service.refresh_run(tx, run_id)

    return {
        "run": run,
        "outputs": outputs,
        "validity_reasons": reasons,
        "warnings": warnings,
    }


def _compute_validity(
    repo: Repository,
    session: Session,
    run: dict[str, Any],
    outputs: list[dict[str, Any]],
    spec: FinishSpec,
) -> tuple[str, list[str]]:
    reasons: list[str] = []
    if run["validity"] == Validity.INVALIDATED.value:
        return Validity.INVALIDATED.value, ["运行已失效"]
    if spec.execution_status != ExecutionStatus.SUCCEEDED.value:
        reasons.append(f"execution_status={spec.execution_status}，不视为成功")
        return Validity.UNKNOWN.value, reasons
    if not run["input_complete"]:
        reasons.append("输入依赖不完整（存在未登记输入）")
        return Validity.UNKNOWN.value, reasons
    parents = repo.dependencies_of(run["id"])
    for parent in parents:
        parent_run = repo.find_run(parent["parent_run_id"])
        if parent_run is None:
            reasons.append("上游运行记录缺失")
            return Validity.UNKNOWN.value, reasons
        if parent_run["validity"] == Validity.INVALIDATED.value:
            reasons.append(f"上游运行 {parent_run['id'][:8]} 已失效")
            return Validity.UNKNOWN.value, reasons
        if parent_run["validity"] != Validity.VALID.value:
            reasons.append(f"上游运行 {parent_run['id'][:8]} 尚未验证")
    inputs = [a for a in repo.refs_of_run(run["id"]) if a["ref_role"] == "input"]
    for artifact in inputs:
        path = session.root / artifact["relpath"]
        if not path.exists():
            reasons.append(f"输入文件缺失: {artifact['relpath']}")
        elif artifact_availability(session.root, artifact)[1] is not None:
            reasons.append(f"输入文件指纹已变化: {artifact['relpath']}")
    for artifact in outputs:
        if artifact["storage_status"] != "present":
            reasons.append(f"输出文件缺失: {artifact['relpath']}")
    if reasons:
        return Validity.UNKNOWN.value, reasons
    return Validity.VALID.value, reasons


# --------------------------------------------------------------------------- #
# Inspection
# --------------------------------------------------------------------------- #
def inspect_run(session: Session, run_id: str) -> dict[str, Any]:
    repo = session.repo
    run = repo.run(run_id)
    node = repo.node(run["node_id"])
    module = repo.module(node["module_id"])
    parents = repo.dependencies_of(run_id)
    children = repo.dependents_of(run_id)
    artifacts = repo.refs_of_run(run_id)
    events = repo.events(limit=50, target_id=run_id)
    branches = repo.branches_with_tip(run_id)
    warnings: list[str] = []
    if not run["input_complete"]:
        warnings.append("依赖关系不完整：存在未登记的输入，追溯范围可能不足")
    if run["validity"] == "invalidated":
        warnings.append(f"该运行已失效：{run['invalidation_reason'] or '未记录原因'}")
    if run["execution_status"] == "succeeded" and run["validity"] == "unknown":
        warnings.append("运行成功但未取得有效状态；请检查输入完整性与文件指纹")
    return {
        "run": run,
        "node": node,
        "module": module,
        "parents": parents,
        "children": children,
        "artifacts": artifacts,
        "eligibility": assess_runs(session, {run_id}, known_refs={run_id: artifacts})[run_id],
        "branches": branches,
        "external_jobs": repo.external_jobs(run_id=run_id),
        "events": events,
        "warnings": warnings,
    }


def list_runs(
    session: Session,
    *,
    module_id: str | None = None,
    node_id: str | None = None,
    validity: str | None = None,
) -> list[dict[str, Any]]:
    repo = session.repo
    runs = repo.runs(node_id=node_id)
    nodes = {n["id"]: n for n in repo.nodes(module_id)}
    if module_id:
        runs = [r for r in runs if r["node_id"] in nodes]
    if validity:
        runs = [r for r in runs if r["validity"] == validity]
    return [
        {
            **run,
            "node_name": nodes.get(run["node_id"], {}).get("logical_name"),
            "module_id": nodes.get(run["node_id"], {}).get("module_id"),
        }
        for run in runs
    ]


def _local_graph(
    repo: Repository, root: str, depth: int | None
) -> tuple[set[str], list[tuple[str, str]]]:
    selected = {root}
    if depth is not None and depth <= 0:
        return selected, []
    frontier = {root}
    edges = set()
    if depth is None:
        # The default view includes immediate children as well as parents.
        selected.update(child for _, child in repo.adjacent_edges(frontier, upstream=False))
    for _ in range(1 if depth is None else depth):
        incoming = repo.adjacent_edges(frontier, upstream=True)
        edges.update(incoming)
        frontier = {parent for parent, _ in incoming} - selected
        selected.update(frontier)
        if not frontier:
            break

    # Include edges between boundary nodes, even if traversal did not use them.
    boundary = selected - {root} if depth is None else frontier
    edges.update(repo.adjacent_edges(boundary, upstream=True))
    return selected, sorted((p, c) for p, c in edges if p in selected)


def graph_view(
    session: Session,
    *,
    module_id: str | None = None,
    branch_id: str | None = None,
    run_id: str | None = None,
    depth: int | None = None,
) -> dict[str, Any]:
    repo = session.repo
    if run_id:
        root = resolve_run(session, run_id)
        selected, edges = _local_graph(repo, root["id"], depth)
        node_rows = repo.graph_nodes(ids=selected)
    else:
        if branch_id:
            from .branches import branch_closure

            node_rows = repo.graph_nodes(ids=branch_closure(session, branch_id))
        else:
            node_rows = repo.graph_nodes(module_id=module_id)
        selected = {row["run_id"] for row in node_rows}
        if branch_id or module_id:
            edges = sorted((p, c) for p, c in repo.adjacent_edges(selected, upstream=True) if p in selected)
        else:
            edges = repo.dependency_edges()

    selected_edges = [{"parent": p, "child": c} for p, c in edges]
    in_degree = Counter(c for _, c in edges)
    out_degree = Counter(p for p, _ in edges)
    for row in node_rows:
        row["shared"] = out_degree[row["run_id"]] > 1
        row["multi_parent"] = in_degree[row["run_id"]] > 1
    roots = [row["run_id"] for row in node_rows if not in_degree[row["run_id"]]]
    return {
        "nodes": node_rows,
        "edges": selected_edges,
        "roots": roots,
        "shared_runs": [row["run_id"] for row in node_rows if row["shared"]],
        "note": "共享上游会在多个分支中出现；--format json 可获得完整边集合",
    }


def to_dot(data: dict[str, Any]) -> str:
    lines = ["digraph bioflow {", "  rankdir=LR;", '  node [shape=box, style=rounded, fontname="Helvetica"];']
    for node in data["nodes"]:
        label = f"{node['node']} v{node['version']}\\n{node['execution_status']}/{node['validity']}"
        style = ", style=filled, fillcolor=\"#e8f5e9\"" if node["validity"] == "valid" else ""
        if node["validity"] == "invalidated":
            style = ", style=filled, fillcolor=\"#ffebee\""
        lines.append(f'  "{node["run_id"]}" [label="{label}"{style}];')
    for edge in data["edges"]:
        lines.append(f'  "{edge["parent"]}" -> "{edge["child"]}";')
    lines.append("}")
    return "\n".join(lines)


def to_mermaid(data: dict[str, Any]) -> str:
    """Mermaid flowchart; renders on GitHub/文档站，不需要本地图形库。"""
    ids = {node["run_id"]: f"n{index}" for index, node in enumerate(data["nodes"])}
    lines = [
        "flowchart LR",
        "  classDef valid fill:#e8f5e9,stroke:#2e7d32;",
        "  classDef invalidated fill:#ffebee,stroke:#c62828;",
        "  classDef unknown fill:#f5f5f5,stroke:#757575;",
    ]
    for node in data["nodes"]:
        label = (
            f"{node['node']} v{node['version']}<br/>"
            f"{node['execution_status']}/{node['validity']}"
        ).replace('"', "#quot;")
        lines.append(f'  {ids[node["run_id"]]}["{label}"]')
        css = {
            "valid": "valid",
            "invalidated": "invalidated",
        }.get(node["validity"], "unknown")
        lines.append(f"  class {ids[node['run_id']]} {css};")
    for edge in data["edges"]:
        if edge["parent"] in ids and edge["child"] in ids:
            lines.append(f"  {ids[edge['parent']]} --> {ids[edge['child']]}")
    return "\n".join(lines)


def resolve_run(session: Session, ref: str) -> dict[str, Any]:
    repo = session.repo
    run = repo.find_run(ref)
    if run:
        return run
    matches = repo.run_ids_with_prefix(ref)
    if len(matches) == 1:
        return repo.run(matches[0])
    if len(matches) > 1:
        raise UsageError(
            "运行 ID 前缀不唯一，请提供更长的 ID",
            details={"prefix": ref, "matches": matches},
        )
    raise NotFoundError(
        "找不到运行；请使用 run ID（不接受“最新版本”这类隐式引用）",
        details={"ref": ref},
        recovery_hint="bioflow run list 可查看可用运行",
    )


# --------------------------------------------------------------------------- #
# Cascade invalidation
# --------------------------------------------------------------------------- #
def preview_invalidation(session: Session, run_id: str, reason: str) -> dict[str, Any]:
    if not reason or not reason.strip():
        raise UsageError("必须提供失效原因", recovery_hint="--reason 'QC 方法不正确'")
    repo = session.repo
    root_run = repo.run(run_id)
    if root_run["validity"] == Validity.INVALIDATED.value:
        raise ConflictError(
            "该运行已经失效",
            details={"run_id": run_id, "reason": root_run["invalidation_reason"]},
        )
    affected = closure(repo, {run_id}, upstream=False)
    runs = repo.graph_nodes(ids=affected, include_completeness=True)
    refs = repo.refs_for_runs(affected)
    artifacts = [a for r in runs for a in refs.get(r["run_id"], ())]
    seen: dict[str, dict[str, Any]] = {}
    for artifact in artifacts:
        seen.setdefault(artifact["id"], artifact)
    estimated = sum(int(a.get("size_bytes") or 0) for a in seen.values())
    warnings: list[str] = []
    unknown_deps = [r for r in runs if not r["input_complete"]]
    if unknown_deps:
        warnings.append(
            f"{len(unknown_deps)} 个受影响运行的依赖登记不完整，实际影响范围可能更大"
        )
    root_row = next(row for row in runs if row["run_id"] == run_id)
    return {
        "root_run": {
            "id": root_run["id"],
            "node": root_row["node"],
            "version": root_run["version"],
        },
        "reason": reason,
        "affected_runs": [
            {
                "id": r["run_id"],
                "node": r["node"],
                "version": r["version"],
                "validity": r["validity"],
                "review_status": r["review_status"],
            }
            for r in runs
        ],
        "affected_artifacts": [
            {
                "id": a["id"],
                "relpath": a["relpath"],
                "kind": a["kind"],
                "size_bytes": a.get("size_bytes"),
                "producing_run_id": a.get("producing_run_id"),
            }
            for a in seen.values()
        ],
        "estimated_bytes": estimated,
        "notes": [
            "原始数据与受保护资源不受影响",
            "独立分支不受影响；被失效分支的末端将被报告为不可用",
            "失效不删除任何文件，也不自动重算",
        ],
        "warnings": warnings,
        "base_revision": session.revision,
    }


def apply_invalidation(
    session: Session,
    repo: Repository,
    *,
    tx,
    plan: dict[str, Any],
) -> dict[str, Any]:
    """Apply a prepared invalidation plan inside an existing write transaction."""
    payload = plan["plan"]
    root_id = payload["root_run"]["id"]
    reason = payload["reason"]
    affected = [root_id, *sorted(closure(repo, {root_id}, upstream=False) - {root_id})]
    updated = []
    for rid in affected:
        run = repo.find_run(rid)
        if run is None or run["validity"] == Validity.INVALIDATED.value:
            continue
        run_reason = reason if rid == root_id else f"上游运行 {root_id[:8]} 失效: {reason}"
        repo.update_run(rid, validity=Validity.INVALIDATED.value, invalidation_reason=run_reason)
        updated.append(rid)
        from . import index as index_service

        index_service.refresh_run(tx, rid)
    session.event(
        tx,
        "cascade_invalidate",
        target_type="run",
        target_id=root_id,
        reason=reason,
        payload={"affected": updated, "count": len(updated)},
    )
    return {"invalidated": updated, "count": len(updated)}


def invalidate_run(session: Session, run_id: str, reason: str) -> dict[str, Any]:
    """Convenience wrapper: preview + prepare in one call (still needs apply)."""
    from .plans import prepare_plan

    revision = session.revision
    preview = preview_invalidation(session, run_id, reason)
    plan = prepare_plan(
        session,
        kind="invalidate",
        request={"run_id": run_id, "reason": reason},
        plan=preview,
        expected_revision=revision,
    )
    return {"preview": preview, "plan": plan}


def set_validation_status(session: Session, run_id: str, status: str) -> dict[str, Any]:
    if status not in {"unverified", "passed", "failed"}:
        raise UsageError("validation_status 只能是 unverified/passed/failed")
    run = session.repo.run(run_id)
    with session.write() as tx:
        repo = Repository(tx.conn)
        repo.update_run(run_id, validation_status=status)
        session.event(
            tx,
            "run_validation_recorded",
            target_type="run",
            target_id=run_id,
            payload={"from": run["validation_status"], "to": status},
        )
    return session.repo.run(run_id)


def mark_artifact_protected(session: Session, artifact_id: str, protected: bool) -> dict[str, Any]:
    artifact = session.repo.artifact(artifact_id)
    if not protected and artifact["protected"]:
        raise SafetyError(
            "不能取消受保护标记",
            details={"artifact_id": artifact_id},
            recovery_hint="保护属性只能由用户手工调整配置",
        )
    with session.write() as tx:
        repo = Repository(tx.conn)
        repo.update_artifact(artifact_id, protected=protected)
        session.event(
            tx,
            "artifact_protection_changed",
            target_type="artifact",
            target_id=artifact_id,
            payload={"protected": protected},
        )
    return session.repo.artifact(artifact_id)


__all__ = [
    "create_node",
    "list_nodes",
    "register_run",
    "finish_run",
    "inspect_run",
    "list_runs",
    "resolve_run",
    "preview_invalidation",
    "apply_invalidation",
    "invalidate_run",
    "set_validation_status",
]


def start_handoff(session: Session, node_id: str, spec: HandoffStart) -> dict[str, Any]:
    """Commit registration, observation and checkpoint under one request key."""
    from .checkpoints import save_checkpoint_in_tx
    from .external_jobs import record_job_observation_in_tx

    def apply(tx: WriteTx) -> dict[str, Any]:
        result = _register_run(session, tx, node_id, spec)
        run_id = result["run"]["id"]
        node = result.pop("node")
        job = record_job_observation_in_tx(session, tx, run_id, spec.observation)
        checkpoint = save_checkpoint_in_tx(session, tx, CheckpointSpec(
            session_key=spec.session_key, task=spec.method or node["logical_name"],
            module_id=node["module_id"], run_ids=[run_id], next_steps=spec.next_steps,
        ))
        return {**result, **job, "checkpoint_id": checkpoint["id"], "session_key": spec.session_key}

    return _apply_run_request(session, "register", node_id, spec, apply)


def finish_handoff(session: Session, run_id: str, spec: HandoffFinish) -> dict[str, Any]:
    """Reject an unrelated or stale observation before finalizing the existing run."""
    from .external_jobs import record_job_observation_in_tx

    def apply(tx: WriteTx) -> dict[str, Any]:
        obs = spec.observation
        if Repository(tx.conn).external_job(run_id, obs.scheduler, obs.job_id) is None:
            raise ConflictError("该运行没有登记此调度器和作业 ID")
        job = record_job_observation_in_tx(session, tx, run_id, obs)
        if job["observation_result"] == "stale":
            raise ConflictError("观测早于已登记的作业状态，请重新查询")
        return {**_finish_run(session, tx, run_id, spec), **job}

    return _apply_run_request(session, "finish", run_id, spec, apply)
