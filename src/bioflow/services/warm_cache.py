"""Explicit, revision-scoped projections in the project's existing index metadata."""

import hashlib
import json
from collections import Counter

from ..core.errors import ConflictError, UsageError
from ..core.health import graph_issues
from ..core.ids import canonical_json
from ..core.state_rules import is_usable
from . import review_cache

PREFIX = "warm:v1:"
HEAD_SIZE = 128
MAX_BYTES = 16 * 1024 * 1024


def _generation(session):
    row = session.db.connection.execute(
        "SELECT project_id, revision, (SELECT id FROM events ORDER BY rowid DESC LIMIT 1) FROM project_meta"
    ).fetchone()
    return tuple(row)


def read(session, name, *, verify_only=False):
    """A miss always falls through to the live repository, including during writes."""
    conn = session.db.connection
    if conn.in_transaction or not review_cache.enabled():
        return None
    generation = review_cache.generation(session, name)
    if generation is None:
        return None
    return _decode(conn, name, generation, verify_only)


def _decode(conn, name, generation, verify_only=False):
    key = PREFIX + name + ":" + str(generation[2])
    row = conn.execute(
        "SELECT CAST(value AS BLOB) FROM context_index_meta WHERE key=? AND length(CAST(value AS BLOB))<=?",
        (key, MAX_BYTES + 1024),
    ).fetchone()
    if not row or not isinstance(row[0], bytes):
        return None
    try:
        header, data = row[0].decode().split("\n", 1)
        if header != _header(key, generation, data):
            return None
        return True if verify_only else json.loads(data)
    except (ValueError, RecursionError):
        return None


def _header(key, generation, data):
    return canonical_json([key, generation, hashlib.sha256(data.encode()).hexdigest()])


NAMES = ("graph", "issues", "candidates", "summary", "inventory")
_PATCHES = {
    "graph": {"run_validation_recorded", "run_registered", "run_finished", "dependency_revised"},
    "inventory": {"artifact_registered", "artifact_status_refreshed"},
}


def _nodes(repo, ids=None):
    nodes = repo.graph_nodes(ids=ids, include_completeness=True)
    for row in nodes:
        row.pop("method", None)
        row["input_complete"] = bool(row["input_complete"])
    return nodes


def _patch(session, name):
    """Only replay small, fully understood edits against a verified earlier entry."""
    conn = session.db.connection
    if not review_cache.enabled() or conn.in_transaction or name not in _PATCHES:
        return None
    events = conn.execute(
        "SELECT id,revision,action,target_id FROM events ORDER BY rowid DESC LIMIT ?",
        (review_cache.HISTORY_LIMIT,),
    )
    changed = set()
    inserted = set()
    for event, revision, action, target in events:
        if name not in review_cache.affected(action, target):
            continue
        if action in {"query_cache_warmed", "query_cache_entry_updated"}:
            if not changed:
                return None
            data = _decode(conn, name, (session.project_id, revision, event))
            break
        if name == "graph" and action == "plan_applied:discovery":
            # The plan audit stores at most 20 IDs. A truncated list is never a patch.
            row = conn.execute("SELECT payload_json FROM events WHERE id=?", (event,)).fetchone()
            try:
                ids = json.loads(row[0])["result"]["run_ids"]
            except (TypeError, KeyError, ValueError, RecursionError):
                return None
            if (
                not isinstance(ids, list)
                or len(ids) > 20
                or any(not isinstance(rid, str) or not rid or rid == "..." for rid in ids)
            ):
                return None
            inserted.update(ids)
            changed.update(ids)
            if len(changed) > 256:
                return None
            continue
        if action not in _PATCHES[name] or not target:
            return None
        if action in {"run_registered", "dependency_revised"}:
            inserted.add(target)
        changed.add(target)
        if len(changed) > 256:
            return None
    else:
        return None
    if data is None:
        return None
    if name == "graph":
        independent = True
        updates = {r["run_id"]: r for r in _nodes(session.repo, changed)}
        if updates.keys() != changed:
            return None
        for i, row in enumerate(data[0]):
            if row["run_id"] in updates:
                data[0][i] = updates.pop(row["run_id"])
        if updates.keys() != inserted:
            return None
        if inserted:
            data[0].extend(updates.values())
            data[0].sort(key=lambda row: row["run_id"])
            added = session.repo.adjacent_edges(inserted, upstream=True)
            # An edge between two new runs needs a fresh cycle check.
            independent = all(parent not in inserted for parent, _ in added)
            data[1].extend([parent, child] for parent, child in added)
            data[1].sort()
        return data, len(changed), independent
    else:
        updates = session.repo.inventory_updates(changed)
        if updates is None:
            return None
        data.update(updates)
        if len(data) > 100_000:
            return None
    return data, len(changed)


def live(session, name):
    value = read(session, name)
    if value is not None:
        return value
    patched = _patch(session, name)
    return patched[0] if patched else None


def _verified_dag(session):
    """Only new children and status edits can follow a verified acyclic baseline."""
    conn = session.db.connection
    for event, revision, action, target in conn.execute(
        "SELECT id,revision,action,target_id FROM events ORDER BY rowid DESC LIMIT ?",
        (review_cache.HISTORY_LIMIT,),
    ):
        if action == "query_cache_warmed" or (
            action == "query_cache_entry_updated" and target == "issues"
        ):
            issues = _decode(conn, "issues", (session.project_id, revision, event))
            return issues is not None and not any(
                row["code"] in {"dependency_cycle", "dangling_dependency"} for row in issues
            )
        if action == "query_cache_entry_updated":
            continue
        if "graph" in review_cache.affected(action, target) and action not in _PATCHES["graph"]:
            return False
    return False


def _build(session, needed, patched, incremental):
    repo = session.repo
    nodes = None
    if needed.intersection({"graph", "issues"}):
        prior = _patch(session, "graph") if incremental and "graph" in needed else None
        graph = prior[0] if prior else read(session, "graph") if "graph" not in needed else None
        if graph is None:
            nodes = _nodes(repo)
            edges = sorted(repo.dependency_edges())
        else:
            nodes, edges = graph
        if len(nodes) + len(edges) <= 150_000:
            if "graph" in needed:
                if prior:
                    patched["graph"] = prior[1]
                yield "graph", [nodes, edges]
            if "issues" in needed:
                issues = graph_issues(
                    nodes,
                    edges,
                    repo.unlinked_inputs(),
                    repo.interrupted_plan_ids(),
                    verified_dag=bool(prior and prior[2] and _verified_dag(session)),
                )
                if len(issues) <= 50_000:
                    yield "issues", issues
    if needed.intersection({"candidates", "summary"}) and nodes is None:
        nodes = _nodes(repo)
    if needed.intersection({"candidates", "summary"}) and len(nodes) <= 100_000:
        candidates = []
        heads = [[], []]
        totals = [0, 0]
        for r in repo.context_candidates(None, None, search=False, labels=True):
            usable = is_usable(r)
            group = int(not usable)
            totals[group] += 1
            if len(heads[group]) < HEAD_SIZE:
                heads[group].append(r["id"])
            candidates.append(
                [
                    r["id"],
                    r["module_id"],
                    r["logical_name"],
                    r["review_status"],
                    r["input_complete"],
                    usable,
                ]
            )
        yield "candidates", candidates
        yield (
            "summary",
            {
                "heads": heads,
                "totals": totals,
                "incomplete": sum(not n["input_complete"] for n in nodes),
                "states": dict(Counter(n["execution_status"] for n in nodes)),
                "modules": dict(Counter(n["module_id"] for n in nodes)),
            },
        )
    if "inventory" in needed:
        prior = _patch(session, "inventory") if incremental else None
        if prior:
            patched["inventory"] = prior[1]
        baseline = prior[0] if prior else repo.inventory_baseline()
        if len(baseline) <= 100_000:
            yield "inventory", baseline


def warm(session, *, clear=False, incremental=False):
    if not review_cache.enabled() and incremental:
        raise UsageError("查询缓存已禁用，请启用后再执行增量刷新")
    if clear and incremental:
        raise UsageError("--clear 和 --incremental 不能同时使用")
    generation = _generation(session)
    reused = []
    if incremental:
        reused = [k for k in NAMES if read(session, k, verify_only=True)]
    needed = set(NAMES) - set(reused)
    patched = {}
    data = {}
    if not clear and needed:
        for key, value in _build(session, needed, patched, incremental):
            if key not in needed:
                continue
            text = canonical_json(value)
            if len(text.encode()) <= MAX_BYTES:
                data[key] = text
    result = {"revision": generation[1], "stored": list(data)}
    if incremental:
        result.update(
            reused=reused,
            patched={k: n for k, n in patched.items() if k in data},
            rebuilt=[k for k in data if k not in patched],
            skipped=sorted(needed - data.keys()),
        )
        if not needed:
            if generation != _generation(session):
                raise ConflictError("检查缓存期间项目已变化，请重新执行")
            return result
    with session.write(bump_revision=False) as tx:
        if generation != _generation(session):
            raise ConflictError("建立缓存期间项目已变化，请重新执行")
        if not incremental:
            tx.conn.execute("DELETE FROM context_index_meta WHERE key GLOB 'warm:*'")
            action = "query_cache_cleared" if clear else "query_cache_warmed"
            event = session.event(tx, action, target_type="project", payload=result)
        for name in NAMES:
            if name not in needed or clear:
                continue
            if incremental:
                tx.conn.execute(
                    "DELETE FROM context_index_meta WHERE key GLOB ?", (f"warm:*:{name}:*",)
                )
                event = session.event(
                    tx,
                    "query_cache_entry_updated",
                    target_type="cache",
                    target_id=name,
                    payload={"stored": name in data, "patched": patched.get(name, 0)},
                )
            if name not in data:
                continue
            text = data[name]
            key = PREFIX + name + ":" + event
            header = _header(key, (*generation[:2], event), text)
            tx.conn.execute(
                "INSERT INTO context_index_meta(key,value) VALUES (?,?)",
                (key, header + "\n" + text),
            )
    return result


def stats(session):
    keys = session.db.connection.execute(
        "SELECT key, length(CAST(value AS BLOB)) FROM context_index_meta WHERE key GLOB 'warm:*'"
    ).fetchall()
    stale = []
    for key, _ in keys:
        name, _, event = key.removeprefix(PREFIX).partition(":")
        anchor = review_cache.generation(session, name)
        if not key.startswith(PREFIX) or not anchor or anchor[2] != event:
            stale.append(name)
    return {
        "current": bool(keys) and not stale,
        "stale_entries": sorted(stale),
        "entries": len(keys),
        "bytes": sum(n for _, n in keys),
    }
