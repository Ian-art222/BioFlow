"""Shared, read-only review pages. Only an explicit version expands evidence."""

from ..core.errors import ConflictError, UsageError
from ..core.ids import json_digest
from ..core.paths import normalize_relpath
from . import claims, numbers
from .eligibility import assess_runs


def _key(link):
    return json_digest({k: v for k, v in link.items() if k != "id"})


def _detail(session, row):
    repo = session.repo
    ids = {link["run_id"] for link in row["links"]}
    refs = repo.refs_for_runs(ids)
    checks = assess_runs(session, ids, known_refs=refs)
    nodes = repo.context_page(ids, params=False)
    previous = None
    old = set()
    if row["supersedes_id"]:
        prior = repo.claim(row["supersedes_id"])
        previous = {key: prior[key] for key in ("id", "text", "version", "review_status", "scope")}
        old = {_key(link) for link in prior["links"]}
        present = {_key(x) for x in row["links"]}
        previous["removed_links"] = [
            link["id"] for link in prior["links"] if _key(link) not in present
        ]
    details = []
    for link in row["links"]:
        rid = link["run_id"]
        scripts = [
            {"id": a["id"], "path": a["relpath"]}
            for a in refs.get(rid, [])
            if a["ref_role"] == "script"
        ]
        artifact = repo.artifact(link["artifact_id"])
        details.append(
            {
                **{
                    key: link.get(key)
                    for key in (
                        "id",
                        "run_id",
                        "artifact_id",
                        "relation",
                        "locator",
                        "excerpt",
                        "scope",
                    )
                },
                "path": artifact["relpath"],
                "scripts": scripts,
                "node": nodes[rid]["logical_name"],
                "version": link["run_version"],
                "eligibility": checks[rid],
                "check": numbers.verify(session, link),
                "new": _key(link) not in old,
            }
        )
    return {"links": details, "previous": previous}


def page(session, *, path=None, version_id=None, offset=0, limit=20):
    if (
        offset < 0
        or not 1 <= limit <= 100
        or (version_id is not None and (path is not None or offset))
    ):
        raise UsageError("按版本查看详情或按相对路径分页，limit 取 1 到 100")
    revision = session.revision
    repo = session.repo
    rows = [repo.claim(version_id)] if version_id is not None else claims.current(repo)
    if path is not None:
        path = normalize_relpath(path)
        sources = {a["id"] for a in repo.artifacts(relpath=path)}
        bindings = [ref for aid in sources for ref in repo.refs_for_artifact(aid)]
        runs = {ref["run_id"] for ref in bindings if ref["role"] not in {"output", "evidence"}}
        producers = {ref["run_id"] for ref in bindings} - runs
        runs.update(child for _, child in repo.adjacent_edges(producers, upstream=False))
        downstream = repo.reachable(runs, upstream=False)
        rows = [
            r
            for r in rows
            if any(
                link["artifact_id"] in sources or link["run_id"] in downstream
                for link in r["links"]
            )
        ]
    items = []
    for row in rows[offset : offset + limit]:
        item = {k: row[k] for k in ("id", "claim_id", "version", "review_status", "text", "scope")}
        item.update(**claims.scope_coverage(session, row), link_count=len(row["links"]))
        if version_id is not None:
            item.update(_detail(session, row))
        items.append(item)
    if session.revision != revision:
        raise ConflictError("项目在读取期间变化，请重试")
    return {
        "revision": revision,
        "items": items,
        "next_offset": offset + limit if offset + limit < len(rows) else None,
        "note": "仅供复核。数值匹配与来源资格均不能代替人工科学审阅。",
    }
