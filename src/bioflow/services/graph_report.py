"""Read-only, self-contained dependency graph export."""

from __future__ import annotations

from importlib import resources

from ..core.errors import ConflictError
from ..core.ids import canonical_json
from ..runtime import Session
from .nodes import graph_view


def graph_html(
    session: Session,
    *,
    module_id: str | None = None,
    branch_id: str | None = None,
    run_id: str | None = None,
    depth: int | None = None,
) -> str:
    meta = session.meta
    graph = graph_view(
        session, module_id=module_id, branch_id=branch_id, run_id=run_id, depth=depth
    )
    visible = {node["run_id"] for node in graph["nodes"]}
    # Never embed paths, commands, parameters or evidence from the underlying runs.
    branches = []
    for branch in session.repo.branch_page(None, 0, -1):
        if branch_id and branch_id != branch["id"]:
            continue
        tips = branch["tips"]
        if tips and set(tips) <= visible:
            branches.append(
                {
                    "id": branch["id"],
                    "name": branch["name"],
                    "tips": tips,
                    "status": branch["status"],
                }
            )
    if meta["revision"] != session.revision:
        raise ConflictError("导出期间项目已变化，请重新导出依赖图")
    snapshot = {
        "project": meta["name"],
        "revision": meta["revision"],
        "scoped": bool(module_id or branch_id or run_id),
        "nodes": graph["nodes"],
        "edges": graph["edges"],
        "branches": branches,
    }
    template = (
        resources.files("bioflow.templates").joinpath("graph.html").read_text(encoding="utf-8")
    )
    # HTML parses script end tags even in application/json blocks.
    return template.replace("__BIOFLOW_GRAPH__", canonical_json(snapshot).replace("<", r"\u003c"))
