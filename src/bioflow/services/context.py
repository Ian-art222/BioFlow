"""Context engine: the only sanctioned way for an AI client to read project state.

Default behaviour is deliberately conservative:

* current runs have consistent execution results, valid lineage and a non-rejected review
* available artifacts have live paths and matching registered metadata
* history, when requested, appears under historic_runs with explicit states
* output is budgeted in Unicode characters (never disguised as tokens)
"""

from __future__ import annotations

from typing import Any

from ..core.ids import canonical_json
from ..core.state_rules import is_usable
from ..runtime import Session
from .artifacts import artifact_availability


def _score(texts: list[str], needles: list[str]) -> int:
    if not needles:
        return 0
    haystack = " ".join(t.lower() for t in texts)
    if not all(needle in haystack for needle in needles):
        return 0
    score = 0
    for needle in needles:
        score += 3 if len(needle) > 3 else 2
        for part in haystack.split():
            if needle in part:
                score += 1
    return score


def get_context(
    session: Session,
    *,
    query: str | None = None,
    module_id: str | None = None,
    branch_id: str | None = None,
    include_history: bool | None = None,
    max_chars: int | None = None,
    top_k: int | None = None,
    review_status: str | None = None,
    session_key: str | None = None,
    compact: bool = False,
) -> dict[str, Any]:
    policy = session.policy
    if include_history is None:
        include_history = policy.context.include_history_by_default
    budget = max_chars or policy.context.max_chars
    limit = top_k or policy.context.top_k

    repo = session.repo
    nodes = {n["id"]: n for n in repo.nodes()}
    modules = {m["id"]: m for m in repo.modules()}
    if module_id:
        modules_selected = {module_id: repo.module(module_id)}
    else:
        modules_selected = modules

    runs = repo.runs()
    runs_by_id = {run["id"]: run for run in runs}
    if module_id:
        runs = [r for r in runs if nodes.get(r["node_id"], {}).get("module_id") == module_id]
    chosen_branch = None
    if branch_id:
        from .branches import branch_closure

        closure = branch_closure(session, branch_id)
        runs = [r for r in runs if r["id"] in closure]
        chosen_branch = repo.branch(branch_id)

    query = (query or "").strip()
    needles = list(dict.fromkeys(query.lower().split()))
    fts_hits: set[str] = set()
    if query:
        from . import index as index_service

        for hit in index_service.search(session, query, limit=max(limit * 4, 20)):
            if hit["source_type"] == "run":
                fts_hits.add(hit["source_id"])
    hidden_count = 0
    candidates = []
    history = []
    for run in runs:
        if review_status is not None and run["review_status"] != review_status:
            continue
        hidden = not is_usable(run)
        hidden_count += hidden
        if hidden and not include_history:
            continue
        artifacts = repo.refs_of_run(run["id"]) if query or not hidden else []
        texts = [
            nodes.get(run["node_id"], {}).get("logical_name") or "",
            run["method"] or "",
            run["id"],
            *run["params"],
            *[str(v) for v in run["params"].values()],
            *[artifact["relpath"] for artifact in artifacts],
        ]
        score = _score(texts, needles) + (10 if run["id"] in fts_hits else 0)
        if query and score == 0:
            continue
        (history if hidden else candidates).append((score, run["created_at"], run, artifacts))
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)

    current_runs = []
    current_artifacts = []
    unavailable_artifacts = []
    availability = {}
    for score, _, run, artifacts in candidates[:limit]:
        node = nodes.get(run["node_id"], {})
        current_runs.append(
            {
                "run_id": run["id"],
                "node": node.get("logical_name"),
                "node_id": run["node_id"],
                "module": modules.get(node.get("module_id"), {}).get("name"),
                "version": run["version"],
                "method": run["method"],
                "params": run["params"],
                "execution_status": run["execution_status"],
                "validation_status": run["validation_status"],
                "validity": run["validity"],
                "review_status": run["review_status"],
                "input_complete": run["input_complete"],
                "started_at": run["started_at"],
                "ended_at": run["ended_at"],
                "match_score": score,
                "validity_note": "有效" if run["validity"] == "valid" else run["validity"],
            }
        )
        for artifact in artifacts:
            artifact_id = artifact["id"]
            producer_id = artifact["producing_run_id"]
            if artifact_id not in availability:
                availability[artifact_id] = artifact_availability(session.root, artifact)
            exists, unavailable_reason = availability[artifact_id]
            if producer_id and unavailable_reason is None:
                producer = runs_by_id.get(producer_id)
                if producer is None or not is_usable(producer):
                    unavailable_reason = "producer_unusable"
            destination = unavailable_artifacts if unavailable_reason else current_artifacts
            destination.append(
                {
                    "artifact_id": artifact_id,
                    "relpath": artifact["relpath"],
                    "kind": artifact["kind"],
                    "role": artifact["ref_role"],
                    "exists": exists,
                    "storage_status": artifact["storage_status"],
                    "producing_run_id": producer_id,
                    "referenced_by_run_id": run["id"],
                    "run_validity": run["validity"],
                    "unavailable_reason": unavailable_reason,
                }
            )

    warnings: list[dict[str, Any]] = []
    if query and not candidates and not history:
        warnings.append({"code": "no_matches", "message": "当前查询范围内没有匹配的运行"})
    if not include_history and hidden_count:
        warnings.append(
            {
                "code": "historic_objects_hidden",
                "message": f"{hidden_count} 个当前不可用的运行未包含；如需诊断请使用 include_history",
            }
        )
    incomplete = [r for r in runs if not r["input_complete"]]
    if incomplete:
        warnings.append(
            {
                "code": "incomplete_dependencies",
                "message": f"{len(incomplete)} 个运行的依赖登记不完整，追溯范围可能不足",
            }
        )
    missing = [a for a in unavailable_artifacts if a["unavailable_reason"] == "missing_on_disk"]
    if missing:
        warnings.append(
            {
                "code": "missing_artifacts",
                "message": f"{len(missing)} 个入口文件在磁盘上不存在",
            }
        )
    if len(unavailable_artifacts) > len(missing):
        warnings.append({"code": "unavailable_artifacts", "message": "部分成果当前不可用，请查看原因"})
    if repo.latest_document_export("progress", policy.documents.progress) is None:
        warnings.append(
            {
                "code": "formal_document_not_verified",
                "message": "Project_Progress.txt 尚无 BioFlow 显式更新记录，其内容可能过时",
            }
        )

    checkpoint = repo.latest_checkpoint(session_key, module_id=module_id, branch_id=branch_id)
    checkpoint_payload = None
    if checkpoint:
        checkpoint_payload = {
            "id": checkpoint["id"],
            "created_at": checkpoint["created_at"],
            "task": checkpoint["task"].get("task"),
            "session_key": checkpoint["session_key"],
        }
        for run_id in checkpoint["task"].get("run_ids", []):
            run = repo.find_run(run_id)
            if run is None or not is_usable(run):
                warnings.append(
                    {
                        "code": "checkpoint_references_invalid_run",
                        "message": f"检查点引用的运行 {run_id[:8]} 当前不可用",
                    }
                )

    payload: dict[str, Any] = {
        "project_summary": {
            "name": session.meta["name"],
            "project_id": session.meta["project_id"],
            "revision": session.revision,
            "profile": policy.project.profile,
            "modules": [
                {
                    "id": m["id"],
                    "name": m["name"],
                    "relpath": m["relpath"],
                    "runs": sum(1 for r in runs if nodes.get(r["node_id"], {}).get("module_id") == m["id"]),
                }
                for m in modules_selected.values()
            ],
            "branch": {"id": chosen_branch["id"], "name": chosen_branch["name"], "status": chosen_branch["status"]}
            if chosen_branch
            else None,
        },
        "applicable_policy": {
            "protected_paths": session.protected_paths(),
            "script": policy.script.model_dump(),
            "figure": policy.figure.model_dump(),
            "table": policy.table.model_dump(),
            "cleanup": policy.cleanup.model_dump(),
            "documents": {
                "progress": policy.documents.progress,
                "parameters": policy.documents.parameters,
                "auto_update_progress": policy.documents.auto_update_progress,
            },
            "sources": session.bundle.sources,
        },
        "current_runs": current_runs,
        "current_artifacts": _dedupe(current_artifacts),
        "unavailable_artifacts": _dedupe(unavailable_artifacts),
        "checkpoint": checkpoint_payload,
        "warnings": warnings,
        "sources": [
            {"type": "sqlite", "path": ".bioflow/state.sqlite", "revision": session.revision},
            *[
                {"type": "artifact", "path": a["relpath"], "storage_status": a["storage_status"]}
                for a in _dedupe(current_artifacts)[:10]
            ],
        ],
        "history_included": bool(include_history),
    }
    if include_history:
        history.sort(key=lambda item: (item[0], item[1]), reverse=True)
        payload["historic_runs"] = [
            {
                "run_id": r["id"],
                "node": nodes.get(r["node_id"], {}).get("logical_name"),
                "execution_status": r["execution_status"],
                "validation_status": r["validation_status"],
                "validity": r["validity"],
                "review_status": r["review_status"],
                "invalidation_reason": r["invalidation_reason"],
            }
            for _, _, r, _ in history[:limit]
        ]

    if compact:
        _compact_context(payload)
    payload, truncated = _enforce_budget(payload, budget)
    if truncated:
        payload["warnings"].append(
            {
                "code": "truncated",
                "message": f"输出超出 {budget} 字符预算，已裁剪；可缩小 module/query 或提高 context.max_chars",
            }
        )
        payload["truncated"] = True
        payload["next_cursor"] = {
            "hint": "使用 module_id + query 缩小范围，或分批查询具体 run_id",
        }
    return payload


def _compact_context(payload: dict[str, Any]) -> None:
    # Artifact paths and producer IDs already identify the sources of the matches.
    payload.pop("applicable_policy")
    payload.pop("sources")
    summary = payload["project_summary"]
    for key in ("project_id", "revision", "profile"):
        summary.pop(key)
    for module in summary["modules"]:
        module.pop("runs")
        if module["relpath"] == module["name"]:
            module.pop("relpath")
    if summary["branch"] is None:
        summary.pop("branch")
    if payload["checkpoint"] is None:
        payload.pop("checkpoint")
    for run in payload["current_runs"]:
        for key in ("started_at", "ended_at", "match_score", "validity_note"):
            run.pop(key)
    for run in payload.get("historic_runs", []):
        run.pop("validation_status")
    for key in ("current_artifacts", "unavailable_artifacts"):
        for artifact in payload[key]:
            artifact.pop("run_validity")
            if artifact["referenced_by_run_id"] == artifact["producing_run_id"]:
                artifact.pop("referenced_by_run_id")
            if artifact["unavailable_reason"] is None:
                artifact.pop("unavailable_reason")


def _dedupe(artifacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for artifact in artifacts:
        seen.setdefault(artifact["artifact_id"], artifact)
    return list(seen.values())


def _enforce_budget(payload: dict[str, Any], budget: int) -> tuple[dict[str, Any], bool]:
    def size(obj: dict[str, Any]) -> int:
        return len(canonical_json(obj))

    if size(payload) <= budget:
        payload["truncated"] = False
        return payload, False
    for key in ("unavailable_artifacts", "current_artifacts", "current_runs", "sources", "historic_runs"):
        while size(payload) > budget and payload.get(key):
            payload[key] = payload[key][:-1]
    if size(payload) > budget and payload.get("applicable_policy"):
        payload["applicable_policy"] = {
            "protected_paths": payload["applicable_policy"]["protected_paths"],
            "sources": payload["applicable_policy"]["sources"],
        }
    while size(payload) > budget and payload.get("current_runs"):
        payload["current_runs"] = payload["current_runs"][:-1]
    while size(payload) > budget and payload.get("current_artifacts"):
        payload["current_artifacts"] = payload["current_artifacts"][:-1]
    payload["truncated"] = True
    return payload, True
