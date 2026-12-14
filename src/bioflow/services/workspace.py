"""Read project documents as evidence, separate from the registered analysis graph."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core.errors import SafetyError, UsageError
from ..core.paths import resolve_project_path
from ..runtime import Session
from .context import get_context
from .modules import prepare_module, resolve_module
from .project import LEGACY_RULES_FILE, RULES_FILE, rules_filename

PAGE = 1200
BRANCH_PAGE = 20


def _page(root: Path, name: str, offset: int) -> dict[str, Any]:
    if name not in (RULES_FILE, LEGACY_RULES_FILE) and (
        Path(name).name != name or not name.lower().endswith(".txt") or "\\" in name
    ):
        raise SafetyError("仅允许读取项目根目录中的正式 TXT 文档")
    path = resolve_project_path(root, name)
    if not path.is_file():
        return {"path": name, "status": "missing"}
    try:
        with path.open(encoding="utf-8-sig") as stream:
            remaining = offset
            while remaining:
                block = stream.read(min(remaining, 8192))
                if not block:
                    raise UsageError("请求的位置超出文档长度")
                remaining -= len(block)
            text = stream.read(PAGE + 1)
    except UnicodeDecodeError:
        return {"path": name, "status": "invalid_encoding"}
    return {"path": name, "status": "ok", "text": text[:PAGE],
            "next_offset": offset + PAGE if len(text) > PAGE else None}


def open_project(
    session: Session, *, module: str | None = None, branch: str | None = None, query: str | None = None,
    document: str | None = None, offset: int = 0, branch_offset: int = 0, detail: str = "compact",
) -> dict[str, Any]:
    if detail not in {"compact", "index"}:
        raise UsageError("项目概览仅支持 compact 或 index")
    if offset < 0 or branch_offset < 0 or (offset and not document):
        raise UsageError("分页位置必须非负，文档续读需指定 document")
    repo = session.repo
    selected = resolve_module(session, module) if module else None
    mid = selected["id"] if selected else None
    if document is None:
        branches = repo.branch_page(mid, branch_offset, BRANCH_PAGE + 1)
        page = {
            "branches": branches[:BRANCH_PAGE],
            "next_branch_offset": branch_offset + BRANCH_PAGE if len(branches) > BRANCH_PAGE else None,
        }
        if branch_offset:
            return page
    policy = session.bundle.applicable_to(selected)
    names = {"progress": policy.documents.progress, "parameters": policy.documents.parameters}
    if document is None or document == "rules":
        names["rules"] = rules_filename(session.root)
    if document is not None:
        if document not in names:
            raise UsageError("未知项目文档")
        return {"documents": {document: _page(session.root, names[document], offset)}}

    chosen = (repo.branch_by_name(branch) or repo.branch(branch)) if branch else None
    return {
        "documents": {
            key: _page(session.root, name, 0) if key == "rules" or detail == "compact"
            else {"path": name, "status": "deferred"}
            for key, name in names.items()
        },
        "resources": policy.resources.model_dump(),
        "layout": prepare_module(session, module_id=mid, dry_run=True)["actions"] if mid else [],
        **page,
        "context": get_context(session, module_id=mid, branch_id=chosen["id"] if chosen else None,
                               query=query, detail=detail),
    }
