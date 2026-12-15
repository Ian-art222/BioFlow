"""Context engine: the only sanctioned way for an AI client to read project state.

Default behaviour is deliberately conservative:

* current runs have consistent execution results, valid lineage and a non-rejected review
* available artifacts have live paths and matching registered metadata
* history, when requested, appears under historic_runs with explicit states
* output is budgeted in Unicode characters (never disguised as tokens)
"""

from __future__ import annotations

import heapq
import os
from collections import Counter, OrderedDict
from itertools import islice
from pathlib import Path
from threading import Lock
from typing import Any

from ..core.errors import ConflictError, UsageError
from ..core.ids import canonical_json, json_digest
from ..core.state_rules import is_usable, run_eligibility
from ..runtime import Session
from . import review_cache, task_context, warm_cache
from .artifacts import artifact_availability, artifact_decision
from .context_delta import Refresh, owner_tag
from .document_state import document_state
from .eligibility import assess_runs


def _score(texts: list[str], needles: list[str]) -> int:
    if not needles:
        return 0
    haystack = " ".join(t.lower() for t in texts)
    if not all(needle in haystack for needle in needles):
        return 0
    score = 0
    parts = haystack.split()
    for needle in needles:
        score += 3 if len(needle) > 3 else 2
        for part in parts:
            if needle in part:
                score += 1
    return score


# Cache only the ranked IDs and scope counts, never a context response.
_rankings: OrderedDict[tuple, tuple] = OrderedDict()
_rank_lock = Lock()


def _rank_cached(session, scope, revision, **options):
    if not review_cache.enabled():
        return _rank_page(session, **options)
    stamp = session.db.context_stamp()
    anchor = (stamp, revision)
    task = options["task"]
    if stamp and not (options["query"] or options["branch_id"]):
        anchor = review_cache.cache_key(session, "focus" if task else "candidates", revision, stamp)
    key = (
        anchor,
        os.getenv("BIOFLOW_SEARCH_FAST") if options["query"] else None,
        scope,
        options["offsets"],
        options["budget"],
        options["count_modules"],
        task_context.rank_key(task) if task is not None else None,
    )
    if stamp is not None:
        with _rank_lock:
            if key in _rankings:
                _rankings.move_to_end(key)
                return _rankings[key]
    result = _rank_page(session, **options)
    groups, _, counts, _, _, _ = result
    if (
        stamp is not None
        and sum(map(len, groups)) + len(counts) <= 256
        and session.db.context_stamp() == stamp
    ):
        with _rank_lock:
            _rankings[key] = result
            _rankings.move_to_end(key)
            if len(_rankings) > 64:
                _rankings.popitem(last=False)
    return result


def _search_literal(needles):
    # SQLite lower() is ASCII-only. Retain the full live fallback for case
    # mappings it cannot reproduce, repr escapes and Python's JSON null spelling.
    for term in sorted(needles, key=len, reverse=True):
        # None is stored as null. Unicode İ and K can lower to ASCII i or k.
        if term in "none" or "i" in term or "k" in term:
            continue
        if all((c.isascii() and (c.isalnum() or c in "_-./")) or "一" <= c <= "鿿" for c in term):
            return term
    return ""


def _search_rows(repo, rows, needles, hits, review_status, include_history):
    literal = _search_literal(needles)
    rows = iter(rows)
    while batch := list(islice(rows, 400)):
        eligible = {
            r["id"] for r in batch
            if (review_status is None or r["review_status"] == review_status)
            and (include_history or is_usable(r))
        }
        fields = repo.search_fields(eligible, hits, literal)
        for r in batch:
            if detail := fields.get(r["id"]):
                r.update(detail)
            yield r


def _rank_page(
    session,
    *,
    query,
    module_id,
    branch_id,
    review_status,
    include_history,
    limit,
    budget,
    offsets,
    count_modules,
    task,
):
    """Keep scope-wide warnings and counts independent of result pagination."""
    needles = list(dict.fromkeys(query.lower().split()))
    fts_hits: set[str] = set()
    fast = bool(query) and os.getenv("BIOFLOW_SEARCH_FAST") != "0"
    diagnostic = None
    if query:
        from . import index as index_service

        fts_hits, diagnostic = index_service.run_hits(session, query, max(limit * 4, 20))

    # Even the shortest history record has >64 characters of mandatory JSON
    # keys. Keep one extra row to ensure truncation is signalled.
    limit = min(limit, budget // 64 + 1)
    repo = session.repo
    if (
        not (query or module_id or branch_id or review_status or task)
        and max(offsets) + limit <= warm_cache.HEAD_SIZE
    ):
        summary = warm_cache.read(session, "summary")
        if summary is not None:
            current, hidden = summary["totals"]
            totals = (current, hidden if include_history else 0)
            groups = ([], [])
            for group, total in enumerate(totals):
                start = offsets[group]
                for pos in range(start, min(total, start + limit)):
                    groups[group].append(
                        ((0, 0) if task is not None else 0, -pos, summary["heads"][group][pos])
                    )
            counts = Counter(summary["modules"]) if count_modules else Counter()
            return groups, totals, counts, hidden, summary["incomplete"], None
    run_counts = Counter()
    incomplete = hidden_count = 0
    totals = [0, 0]
    focus = task_context.TaskFocus(repo, task) if task is not None else None
    focused = [0, 0]
    # SQL supplies recency order. Only retain identities needed through this page.
    groups = ([], [])
    saved = warm_cache.read(session, "candidates") if not query and not branch_id else None
    if saved is None:
        rows = repo.context_candidates(
            module_id, branch_id, search=bool(query) and not fast, labels=bool(focus)
        )
        if fast:
            rows = _search_rows(repo, rows, needles, fts_hits | {query}, review_status, include_history)
    else:
        rows = (
            {
                "id": rid,
                "module_id": mid,
                "logical_name": label,
                "review_status": review,
                "input_complete": complete,
                "usable": usable,
            }
            for rid, mid, label, review, complete, usable in saved
            if not module_id or mid == module_id
        )
    for pos, run in enumerate(rows):
        if count_modules:
            run_counts[run["module_id"]] += 1
        incomplete += not run["input_complete"]
        if review_status is not None and run["review_status"] != review_status:
            continue
        hidden = not (run["usable"] if saved is not None else is_usable(run))
        hidden_count += hidden
        if hidden and not include_history:
            continue
        group = int(hidden)
        score = 0
        if query:
            if "params" not in run:
                continue
            texts = [
                run["logical_name"],
                run["method"] or "",
                run["id"],
                *run["params"],
                *[str(v) for v in run["params"].values()],
                run["paths"] or "",
            ]
            score = _score(texts, needles) + (10 if run["id"] in fts_hits else 0)
            if score == 0:
                continue
        if focus:
            priority = focus.priority(run)
            focused[group] += priority > 0
            score = (priority, score)
        rank = totals[group]
        totals[group] += 1
        entry = (score, -pos, run["id"])
        if not query and not focus:
            if offsets[group] <= rank < offsets[group] + limit:
                groups[group].append(entry)
        elif rank < offsets[group] + limit:
            heapq.heappush(groups[group], entry)
        else:
            heapq.heappushpop(groups[group], entry)

    if query or focus:
        for group, hits in enumerate(groups):
            if focus and not query and (any(focused) or focus.priorities):
                totals[group] = focused[group]
                hits[:] = [entry for entry in hits if entry[0][0]]
            hits.sort(reverse=True)
            del hits[: offsets[group]]
    return groups, tuple(totals), run_counts, hidden_count, incomplete, diagnostic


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
    summary: bool = False,
    detail: str | None = None,
    cursor: str | None = None,
    since: str | None = None,
    since_file: Path | None = None,
) -> dict[str, Any]:
    query = (query or "").strip()
    meta = session.meta
    revision = meta["revision"]
    repo = session.repo
    checkpoint = repo.latest_checkpoint(
        session_key,
        module_id=module_id,
        branch_id=branch_id,
        include_context=since is not None and since != "start",
    )
    automatic = detail == "auto"
    if automatic:
        detail = task_context.select_detail(query, checkpoint)
    index_only = detail == "index"
    focused = detail == "task"
    if detail is not None:
        if detail not in {"full", "compact", "summary", "index", "task"}:
            raise UsageError("detail 仅支持 auto、full、compact、summary、index、task")
        compact = detail == "compact"
        summary = detail == "summary" or focused
    policy = session.policy
    if include_history is None:
        include_history = policy.context.include_history_by_default
    budget = policy.context.max_chars if max_chars is None else max_chars
    limit = policy.context.top_k if top_k is None else top_k
    if focused or automatic:
        if max_chars is None:
            budget = min(budget, 3000)
            if automatic and since is None and since_file is None and not cursor and session_key:
                from .token_usage import adaptive_budget

                budget = adaptive_budget(session, session_key, budget, checkpoint=checkpoint,
                                         scoped=bool(module_id or branch_id))
        if top_k is None:
            limit = min(limit, 3)
    if budget < 1 or limit < 1:
        raise UsageError("max_chars 和 top_k 必须为正数")
    # Bind refresh tokens to the requested mode. A new checkpoint can select
    # a different projection without forcing the client to discard its baseline.
    view = "auto" if automatic else detail if focused or index_only else compact or summary
    scope = json_digest(
        [
            meta["project_id"],
            query,
            module_id,
            branch_id,
            include_history,
            review_status,
            session_key,
            limit,
            view,
            False if automatic else summary,
        ]
    )
    refresh = None
    if since is not None or since_file is not None:
        if cursor is not None:
            raise UsageError("增量跟踪仅适用于首页，续读时请省略增量选项")
        task = checkpoint["task"] if checkpoint else {}
        owner = owner_tag(meta["project_id"], session_key, module_id, branch_id, task)
        refresh = Refresh(
            json_digest([scope, task["task_id"], task["step_id"], task["epoch"]])
            if task.get("task_id") else scope,
            budget,
            since,
            since_file,
            owner=owner,
            checkpoint=checkpoint,
        )
        budget = refresh.page_budget
    offsets = _read_cursor(cursor, revision, scope)
    modules = (
        [repo.module(module_id)] if module_id else ([] if index_only or focused else repo.modules())
    )
    chosen_branch = repo.branch(branch_id) if branch_id else None
    groups, totals, run_counts, hidden_count, incomplete, diagnostic = _rank_cached(
        session,
        scope,
        revision,
        query=query,
        module_id=module_id,
        branch_id=branch_id,
        review_status=review_status,
        include_history=include_history,
        limit=limit,
        budget=budget,
        offsets=offsets,
        count_modules=not (compact or summary or index_only),
        task=(checkpoint["task"] if checkpoint else {})
        if focused or (automatic and checkpoint)
        else None,
    )
    candidates, history = groups
    current_ids = {rid for _, _, rid in candidates}
    page = repo.context_page(current_ids, params=not (summary or index_only))
    page.update(repo.context_page({rid for _, _, rid in history}, params=False))
    if index_only:
        refs = {}
    elif len(candidates) == 1:
        rid = candidates[0][2]
        refs = {rid: repo.refs_of_run(rid)}
    else:
        refs = repo.refs_for_runs(current_ids)

    referenced = set(checkpoint["task"].get("run_ids", [])) if checkpoint else set()
    referenced.update(
        a["producing_run_id"]
        for artifacts in refs.values()
        for a in artifacts
        if a["producing_run_id"]
    )
    states = repo.context_states(referenced | current_ids)
    if any(rid not in states or not is_usable(states[rid]) for rid in current_ids):
        raise ConflictError("运行状态已变化，请重新查询")

    def usable(rid):
        return rid in states and is_usable(states[rid])

    current_runs = []
    current_artifacts = []
    unavailable_artifacts = []
    availability = {}
    for score, _, rid in candidates:
        run = page[rid]
        current_runs.append(
            {
                "run_id": run["id"],
                "node": run["logical_name"],
                "node_id": run["node_id"],
                "module": run["module"],
                "version": run["version"],
                "method": run["method"],
                "params": run.get("params"),
                "execution_status": run["execution_status"],
                "validation_status": run["validation_status"],
                "validity": run["validity"],
                "review_status": run["review_status"],
                "input_complete": run["input_complete"],
                "started_at": run["started_at"],
                "ended_at": run["ended_at"],
                "match_score": score[1] if isinstance(score, tuple) else score,
                "validity_note": "有效" if run["validity"] == "valid" else run["validity"],
            }
        )
        if index_only:
            current_runs[-1]["eligibility"] = run_eligibility({**run, **states[rid]})
        for artifact in refs.get(rid, []):
            artifact_id = artifact["id"]
            producer_id = artifact["producing_run_id"]
            if artifact_id not in availability:
                availability[artifact_id] = artifact_availability(session.root, artifact)
            exists, unavailable_reason = availability[artifact_id]
            if producer_id and unavailable_reason is None and not usable(producer_id):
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

    checks = {}
    if not index_only:
        checks = assess_runs(session, current_ids | referenced, availability=availability, known_refs=refs)
        by_id = {a["id"]: a for group in refs.values() for a in group}
        for entry in current_artifacts + unavailable_artifacts:
            aid = entry["artifact_id"]
            entry.update(artifact_decision(by_id[aid], availability[aid], checks))
        for item in current_runs:
            decision = checks[item["run_id"]]
            if compact or summary:
                # These views already carry the review label. Keep deltas field-local.
                item["reusable"] = decision["reusable"]
                item["formal_evidence"] = decision["formal_evidence"]
                if not decision["reusable"]:
                    item["review_reasons"] = decision["reasons"]["reusable"]
            else:
                item["eligibility"] = decision
    warnings: list[dict[str, Any]] = []
    if diagnostic:
        reason = {"missing": "缺失", "stale": "已过期", "no_hits": "未命中运行", "unavailable": "不可用"}
        warnings.append({"code": "search_" + diagnostic,
                         "message": f"搜索索引{reason[diagnostic]}，已按当前登记记录检索"})
    if query and not any(totals):
        warnings.append({"code": "no_matches", "message": "当前查询范围内没有匹配的运行"})
    if not include_history and hidden_count:
        warnings.append(
            {
                "code": "historic_objects_hidden",
                "message": f"{hidden_count} 个当前不可用的运行未包含；如需诊断请使用 include_history",
            }
        )
    if incomplete:
        warnings.append(
            {
                "code": "incomplete_dependencies",
                "message": f"{incomplete} 个运行的依赖登记不完整，追溯范围可能不足",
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
        warnings.append(
            {"code": "unavailable_artifacts", "message": "部分成果当前不可用，请查看原因"}
        )
    documents, document_warnings = document_state(session)
    warnings.extend(document_warnings)
    if (
        documents["progress"]["integrity"] in {"missing", "untracked"}
        and not documents["progress"]["sha256"]
    ):
        warnings.append(
            {
                "code": "formal_document_not_verified",
                "message": f"{policy.documents.progress} 尚无 BioFlow 显式更新记录，其内容可能过时",
            }
        )

    checkpoint_payload = None
    if checkpoint:
        checkpoint_payload = {
            "id": checkpoint["id"],
            "created_at": checkpoint["created_at"],
            "task": checkpoint["task"].get("task"),
            "session_key": checkpoint["session_key"],
        }
        for run_id in checkpoint["task"].get("run_ids", []):
            if not usable(run_id) or (run_id in checks and not checks[run_id]["reusable"]):
                warnings.append(
                    {
                        "code": "checkpoint_references_invalid_run",
                        "message": f"检查点引用的运行 {run_id[:8]} 当前不可用",
                    }
                )

    payload: dict[str, Any] = {
        "project_summary": {
            "name": meta["name"],
            "project_id": meta["project_id"],
            "revision": revision,
            "profile": policy.project.profile,
            "modules": [
                {
                    "id": m["id"],
                    "name": m["name"],
                    "relpath": m["relpath"],
                    "runs": run_counts[m["id"]],
                }
                for m in modules
            ],
            "branch": {
                "id": chosen_branch["id"],
                "name": chosen_branch["name"],
                "status": chosen_branch["status"],
            }
            if chosen_branch
            else None,
        },
        "current_runs": current_runs,
        "current_artifacts": _dedupe(current_artifacts),
        "unavailable_artifacts": _dedupe(unavailable_artifacts),
        "checkpoint": checkpoint_payload,
        "warnings": warnings,
        "history_included": bool(include_history),
    }
    if include_history:
        payload["historic_runs"] = [
            {
                "run_id": r["id"],
                "node": r["logical_name"],
                "execution_status": r["execution_status"],
                "validation_status": r["validation_status"],
                "validity": r["validity"],
                "review_status": r["review_status"],
                "invalidation_reason": r["invalidation_reason"],
            }
            for r in (page[rid] for _, _, rid in history)
        ]

    if compact or summary or index_only:
        _compact_context(payload, index_only=index_only)
    else:
        payload["applicable_policy"] = {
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
        }
        payload["sources"] = [
            {"type": "sqlite", "path": ".bioflow/state.sqlite", "revision": revision},
            *[
                {"type": "artifact", "path": a["relpath"], "storage_status": a["storage_status"]}
                for a in payload["current_artifacts"][:10] if a["reusable"]
            ],
        ]
    if summary or index_only:
        for run in payload["current_runs"]:
            run.pop("params")
    if index_only:
        payload["artifacts_checked"] = False
        payload.pop("current_artifacts")
        payload.pop("unavailable_artifacts")
        payload["project_summary"].pop("modules")
        if checkpoint:
            payload["checkpoint"] = {"id": checkpoint["id"]}
        for run in payload["current_runs"]:
            run.pop("method")
            run.pop("node_id")
    if automatic:
        payload["selected_detail"] = detail
    if focused:
        for item, (score, _, rid) in zip(payload.get("historic_runs", []), history, strict=True):
            item.update(
                version=page[rid]["version"],
                validation_status=page[rid]["validation_status"],
                relevance=task_context.reason(score, query),
            )
        ranked = task_context.prepare(
            payload, candidates, checkpoint["task"] if checkpoint else {}, query
        )
    if session.revision != revision:
        raise ConflictError("项目在查询期间发生变化，请重新查询")
    result = _enforce_budget(payload, budget, revision, scope, offsets, totals)
    if focused:
        task_context.fill(result, ranked, budget)
    return refresh.reply(result) if refresh else result


def _compact_context(payload: dict[str, Any], *, index_only: bool) -> None:
    # Artifact paths and producer IDs already identify the sources of the matches.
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
        run.pop("invalidation_reason" if index_only else "validation_status")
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


def _cursor(revision: int, scope: str, current: int, history: int) -> str:
    stamp = json_digest([revision, scope, current, history])[:24]
    return f"{revision}.{current}.{history}.{stamp}"


def _read_cursor(cursor: str | None, revision: int, scope: str) -> tuple[int, int]:
    if cursor is None:
        return 0, 0
    try:
        rev, current, history, _ = cursor.split(".")
        start, old = int(current), int(history)
        if int(rev) != revision:
            raise ConflictError("项目修订号已变化，请从第一页重新查询")
    except ValueError as exc:
        raise UsageError("上下文游标格式错误") from exc
    if min(start, old) < 0 or cursor != _cursor(revision, scope, start, old):
        raise UsageError("上下文游标与查询范围不匹配")
    return start, old


def _enforce_budget(
    payload: dict[str, Any],
    budget: int,
    revision: int,
    scope: str,
    offsets: tuple[int, int],
    totals: tuple[int, int],
) -> dict[str, Any]:
    current = payload["current_runs"]
    history = payload.get("historic_runs", [])
    payload["truncated"] = False

    def fits() -> bool:
        positions = (offsets[0] + len(current), offsets[1] + len(history))
        if positions != totals:
            payload["next_cursor"] = _cursor(revision, scope, *positions)
        else:
            payload.pop("next_cursor", None)
        return len(canonical_json(payload)) <= budget

    if fits():
        return payload
    payload["truncated"] = True
    payload["warnings"].append(
        {
            "code": "truncated",
            "message": "部分字段已省略，可提高 max_chars 或按运行 ID 查询",
        }
    )
    payload.pop("sources", None)
    if "applicable_policy" in payload:
        policy = payload["applicable_policy"]
        payload["applicable_policy"] = {"protected_paths": policy["protected_paths"]}
    if fits():
        return payload
    # Keep the first result, its state and warnings even when parameters are large.
    for run in current:
        if "params" in run and len(canonical_json(run["params"])) > budget // 3:
            run.pop("params")
            run["params_omitted"] = True
    if fits():
        return payload

    def shrink(items, minimum, resize):
        # The full list has already failed. Every shorter prefix keeps a cursor.
        lo, hi = minimum, len(items)
        if hi <= lo:
            return False
        resize(lo)
        if not fits():
            return False
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            resize(mid)
            if fits():
                lo = mid
            else:
                hi = mid
        resize(lo)
        return fits()  # restore the cursor for the retained prefix

    old_history = history[:]

    def trim_history(size):
        history[:] = old_history[:size]

    if shrink(history, 0 if current else 1, trim_history):
        return payload

    old_current = current[:]
    files = {
        key: payload[key]
        for key in ("current_artifacts", "unavailable_artifacts")
        if key in payload
    }

    def trim_current(size):
        current[:] = old_current[:size]
        kept = {run["run_id"] for run in current}
        for key, entries in files.items():
            payload[key] = [
                a for a in entries if a.get("referenced_by_run_id", a["producing_run_id"]) in kept
            ]

    if shrink(current, 1, trim_current):
        return payload
    for key in files:
        entries = payload[key]
        if shrink(entries, 0, lambda size, k=key, rows=entries: payload.update({k: rows[:size]})):
            return payload
    payload.pop("checkpoint", None)
    if "modules" in payload["project_summary"]:
        payload["project_summary"]["modules"] = []
        payload["project_summary"]["modules_omitted"] = True
    if current and "params" in current[0]:
        current[0].pop("params")
        current[0]["params_omitted"] = True
    if fits():
        return payload
    # At very small budgets keep an actionable identity, scope, and every warning.
    for key in ("profile", "project_id", "modules", "modules_omitted"):
        payload["project_summary"].pop(key, None)
    for run in current:
        for key in ("started_at", "ended_at", "match_score", "validity_note", "node_id", "method"):
            run.pop(key, None)
    if fits():
        return payload
    for run in current:
        if decision := run.pop("eligibility", None):
            run["reusable"] = decision["reusable"]
            if not decision["reusable"]:
                run["review_reasons"] = decision["reasons"]["reusable"]
    if fits():
        return payload
    if payload["project_summary"].get("branch") is None:
        payload["project_summary"].pop("branch", None)
    brief = {
        "truncated": "已省略，按运行 ID 补读",
        "formal_document_not_verified": "正式文档未核验，可能过时",
    }
    for warning in payload["warnings"]:
        if warning["code"] in brief:
            warning["message"] = brief[warning["code"]]
    if fits():
        return payload
    raise UsageError("字符预算不足以保留运行身份和告警，请提高 max_chars")
