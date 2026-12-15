"""Read-only file impact and dashboard projections over registered provenance."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from copy import deepcopy
from importlib import resources
from itertools import islice

from ..core.errors import ConflictError, UsageError
from ..core.health import SEVERITIES, assess, graph_issues
from ..core.ids import canonical_json
from ..core.paths import normalize_relpath
from . import claim_impact, discovery, project, warm_cache
from .dependency_versions import edit_snapshot
from .eligibility import assess_runs
from .review_cache import Latest

_graph_cache = Latest("graph")
_findings = Latest("issues")
_status = Latest("status")
_traces = Latest("trace")


def _graph(session, revision):
    def build():
        repo = session.repo
        stored = warm_cache.live(session, "graph")
        if stored is None:
            nodes = repo.graph_nodes(include_completeness=True)
            for row in nodes:
                row["input_complete"] = bool(row["input_complete"])
                row.pop("method", None)
            edges = sorted(repo.dependency_edges())
        else:
            nodes, pairs = stored
            edges = list(map(tuple, pairs))
        lookup = {n["run_id"]: n for n in nodes}
        children = defaultdict(list)
        for parent, child in edges:
            if child in lookup:
                children[parent].append(child)
        return {
            "nodes": nodes,
            "lookup": lookup,
            "edges": edges,
            "children": children,
            "states": dict(Counter(n["execution_status"] for n in nodes)),
            "incomplete": sum(not n["input_complete"] for n in nodes),
        }

    return _graph_cache.read(
        session,
        revision,
        build,
        allowed=lambda graph: len(graph["nodes"]) + len(graph["edges"]) <= 150_000,
    )


def _health(session, revision, graph, changes, docs):
    def build():
        stored = warm_cache.read(session, "issues")
        if stored is not None:
            return stored
        repo = session.repo
        index = graph or _graph(session, revision)
        return graph_issues(
            index["nodes"], index["edges"], repo.unlinked_inputs(), repo.interrupted_plan_ids()
        )

    static = _findings.read(session, revision, build, allowed=lambda rows: len(rows) <= 50_000)
    return assess(static, changes, docs)


def _dashboard_status(session, revision):
    def build():
        data = project._registered_status(session)
        data["sources"] = {
            rid: r["source_run_id"] for rid, r in session.repo.dependency_revisions().items()
        }
        return data

    return _status.read(
        session,
        revision,
        build,
        scope=(session.policy.project.profile, session.policy.project.language),
        allowed=lambda d: len(d["sources"]) + len(d["modules"]) + len(d["branches"]) <= 50_000,
    )


NOTE = "按登记路径和依赖评估可能影响。排除目录及未登记关系不在追溯范围内，运行状态未改变。"


def _check(session, revision):
    if session.revision != revision:
        raise ConflictError("项目在查询期间发生变化，请重新读取")


def _trace(repo, changes, graph, branches):
    # Index only the changed paths, matching moved files to the old registration.
    by_path = {c.get("previous_path", c["path"]): c for c in changes}
    linked = defaultdict(set)
    paths = {p for p, c in by_path.items() if c["status"] != "added"}
    for row in repo.impact_bindings(paths):
        if row["producing_run_id"]:
            linked[row["relpath"]].add((row["producing_run_id"], "output"))
        if row["run_id"]:
            linked[row["relpath"]].add((row["run_id"], row["role"]))
    known = graph["lookup"]
    direct = set()
    for path, item in by_path.items():
        refs = sorted((rid, role) for rid, role in linked.get(path, ()) if rid in known)
        item["references"] = [{"run_id": rid, "role": role} for rid, role in refs]
        direct.update(rid for rid, _ in refs)
    children = graph["children"]
    # One shortest witness per affected run. Avoid materialising all paths in a DAG.
    previous = {rid: None for rid in sorted(direct)}
    queue = deque(previous)
    while queue:
        parent = queue.popleft()
        for child in children.get(parent, ()):
            if child not in previous:
                previous[child] = parent
                queue.append(child)
    affected = set(previous)
    downstream = affected - direct
    module_ids = sorted({known[rid]["module_id"] for rid in affected})
    branch_ids = sorted(b["id"] for b in branches if affected.intersection(b["tips"]))
    counts = {
        "files": len(changes),
        "linked_files": len(linked),
        "affected": len(affected),
        "direct": len(direct),
        "downstream": len(downstream),
        "modules": len(module_ids),
        "branches": len(branch_ids),
    }
    return {
        "files": changes,
        "direct_ids": sorted(direct),
        "downstream_ids": sorted(downstream),
        "module_ids": module_ids,
        "branch_ids": branch_ids,
        "counts": counts,
        "via": previous,
        "note": NOTE,
    }


def _impact_trace(session, revision, changes, graph, branches):
    # The same delta can serve a dashboard and multiple impact pages.
    scope = tuple((r["status"], r["path"], r.get("previous_path")) for r in changes)
    return _traces.read(
        session,
        revision,
        lambda: _trace(session.repo, changes, graph, branches),
        scope=scope,
        allowed=lambda report: (
            len(report["files"])
            + len(report["via"])
            + sum(len(f["references"]) for f in report["files"])
            <= 100_000
        ),
    )


def _impact_data(session, path, modules):
    revision = session.revision
    name = normalize_relpath(path) if path is not None else None
    rows = discovery.changes(session, modules=modules)["changes"]
    if name is not None:
        rows = [r for r in rows if name in (r["path"], r.get("previous_path"))]
    repo = session.repo
    if any(r["status"] != "added" for r in rows):
        graph = _graph(session, revision)
        branches = repo.branch_page(None, 0, -1)
    else:
        graph = {"lookup": {}, "children": {}}
        branches = []
    trace = _impact_trace(session, revision, rows, graph, branches)
    _check(session, revision)
    return trace, graph["lookup"], branches


def impact(session, *, path=None, modules=None):
    revision = session.revision
    trace, lookup, branches = _impact_data(session, path, modules)
    result = deepcopy(trace)
    result["runs"] = [dict(lookup[rid]) for rid in result["via"]]
    impacted_branches = set(result["branch_ids"])
    result["branches"] = [
        {"id": b["id"], "name": b["name"]} for b in branches if b["id"] in impacted_branches
    ]
    result["claims"] = claim_impact.affected_claims(session, trace)
    _check(session, revision)
    return result


def impact_page(session, *, path=None, section="runs", offset=0, limit=20, version_id=None):
    if section == "claims":
        from .claim_review import page

        return page(session, path=path, version_id=version_id, offset=offset, limit=limit)
    if version_id is not None:
        raise UsageError("version_id 仅适用 claims")
    if offset < 0 or not 1 <= limit <= 100 or section not in {"runs", "files"}:
        raise UsageError("section 取 runs 或 files，offset 非负，limit 为 1 到 100")
    report, lookup, _ = _impact_data(session, path, None)
    end = offset + limit
    rows = report["files"] if section == "files" else report["via"]
    items = []
    if section == "runs":
        for rid in islice(rows, offset, end):
            items.append({**lookup[rid], "via": rows[rid]})
    else:
        for row in rows[offset:end]:
            items.append({k: v for k, v in row.items() if k != "references"})
            items[-1]["direct_count"] = len({r["run_id"] for r in row["references"]})
    return {
        "section": section,
        "counts": dict(report["counts"]),
        "items": items,
        "note": NOTE,
        "next_offset": end if end < len(rows) else None,
    }


def dashboard(session, *, summary=False, with_eligibility=False, observer=None, include_sources=True):
    revision = session.revision
    status = _dashboard_status(session, revision)
    if status["branches"]:
        from .branches import live_blockers

        status = {**status, "branches": [
            {**b, "usable": not live_blockers(session, b, set(b["tips"]))}
            for b in status["branches"]
        ]}
    meta = {**status["project"], "revision": revision}
    delta = discovery.changes(session, observer=observer) if observer else discovery.changes(session)
    stats = None
    if summary and all(r["status"] == "added" for r in delta["changes"]):
        stats = warm_cache.read(session, "summary")
    graph = None if stats else _graph(session, revision)
    if stats is None:
        stats = graph
    trace = _impact_trace(
        session,
        revision,
        delta["changes"],
        graph or {"lookup": {}, "children": {}},
        status["branches"],
    )
    docs, alerts = project.document_state(session)
    health = _health(session, revision, graph, delta["changes"], docs)
    warnings = status["warnings"] + alerts
    base = {
        "health": {k: v for k, v in health.items() if k != "issues"} if summary else health,
        "project": {k: meta[k] for k in ("name", "revision", "bioflow_version")},
        "counts": deepcopy(status["counts"]),
        "execution": dict(stats["states"]),
        "change_counts": delta["counts"],
        "impact_counts": dict(trace["counts"]),
        "revision_count": len(status["sources"]),
        "incomplete_count": stats["incomplete"],
        "pending_plans": sum(len(w["plan_ids"]) for w in warnings if w["code"] == "pending_plans"),
        "warnings": [{"code": w["code"], "message": w["message"]} for w in warnings],
    }
    if summary:
        _check(session, meta["revision"])
        return {**base, "documents": {k: docs[k]["integrity"] for k in ("progress", "parameters")}}
    nodes = [dict(row) for row in graph["nodes"]]
    # Eligibility observes the filesystem. Never include it in the reusable graph.
    if with_eligibility:
        eligibility = assess_runs(session, {n["run_id"] for n in nodes}, known_edges=graph["edges"], include_sources=include_sources)
        for n in nodes:
            n["eligibility"] = eligibility[n["run_id"]]
    for n in nodes:
        source = status["sources"].get(n["run_id"])
        if source:
            n["source_run_id"] = source
    health["issues"] = [dict(i) for i in health["issues"]]
    for kind in ("progress", "parameters"):
        docs[kind].pop("sha256", None)
    affected = Counter(n["module_id"] for n in nodes if n["run_id"] in trace["via"])
    modules = deepcopy(status["modules"])
    for module in modules:
        module["affected"] = affected[module["id"]]
    _check(session, meta["revision"])
    return {
        **base,
        "edit_snapshot": edit_snapshot(meta["project_id"], meta["revision"]),
        "modules": modules,
        "runs": nodes,
        "edges": list(graph["edges"]),
        "impact": deepcopy(trace),
        "branches": deepcopy(status["branches"]),
        "documents": docs,
    }


def health_report(session, *, severity=None, offset=0, limit=50):
    if severity is not None and severity not in SEVERITIES:
        raise UsageError("严重程度仅支持 error、warning 和 info")
    if offset < 0 or not 1 <= limit <= 100:
        raise UsageError("offset 必须非负，limit 在 1 到 100 之间")
    revision = session.revision
    docs, _ = project.document_state(session)
    changes = discovery.changes(session)["changes"]
    report = _health(session, revision, None, changes, docs)
    _check(session, revision)
    items = [i for i in report["issues"] if not severity or i["severity"] == severity]
    end = offset + limit
    return {
        **report,
        "revision": revision,
        "matched": len(items),
        "issues": [dict(i) for i in items[offset:end]],
        "next_offset": end if end < len(items) else None,
    }


def report(session, format):
    if format not in {"text", "html"}:
        raise UsageError("--format 仅支持 text 或 html")
    data = dashboard(session, with_eligibility=True)
    if format == "text":
        return data
    template = (
        resources.files("bioflow.templates").joinpath("dashboard.html").read_text(encoding="utf-8")
    )
    return template.replace("__DASHBOARD__", canonical_json(data).replace("<", r"\u003c"))
