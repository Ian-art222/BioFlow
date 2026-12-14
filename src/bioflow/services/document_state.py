"""Shared read-only document diagnostics. No raw data or document content in reports."""

from __future__ import annotations

import hashlib
from typing import Any

from ..core.errors import SafetyError, ValidationFailure
from ..runtime import Session
from .progress import _target

MAX_CHECK_BYTES = 4 * 1024 * 1024
MESSAGES = {
    "modified": "内容与上次显式更新不同，请核对外部修改",
    "missing": "上次显式更新后文件缺失",
    "unsafe": "路径不安全或不是普通文件，已跳过核对",
    "unreadable": "读取失败，无法核对内容",
    "oversize": "超过 4 MiB，已跳过自动内容核对",
}


def _inspect_file(session: Session, kind: str, info: dict[str, Any]) -> str:
    try:
        path = _target(session, kind)
        if not path.exists():
            return "missing"
        info["exists"] = True
        info["size"] = path.stat().st_size
        if info["sha256"] is None:
            return "untracked"
        if info["size"] > MAX_CHECK_BYTES:
            return "oversize"
        with path.open("rb") as stream:
            content = stream.read(MAX_CHECK_BYTES + 1)
        if len(content) > MAX_CHECK_BYTES:
            return "oversize"
        return "match" if hashlib.sha256(content).hexdigest() == info["sha256"] else "modified"
    except (SafetyError, ValidationFailure):
        return "unsafe"
    except OSError:
        return "unreadable"


def document_state(session: Session) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    docs = session.policy.documents
    result: dict[str, Any] = {}
    warnings = []
    for kind, rel in (("progress", docs.progress), ("parameters", docs.parameters)):
        latest = session.repo.latest_document_export(kind, rel)
        info = {
            "path": rel,
            "exists": False,
            "last_bioflow_update": latest["timestamp"] if latest else None,
            "sha256": latest["sha256"] if latest else None,
        }
        integrity = _inspect_file(session, kind, info)
        info["integrity"] = integrity
        if latest:
            info["stale"] = integrity != "match"
        elif integrity == "untracked":
            info["note"] = "尚无 BioFlow 显式更新记录"
        if integrity in MESSAGES and (latest or integrity != "missing"):
            warnings.append(
                {
                    "code": "formal_document_" + integrity,
                    "document": kind,
                    "message": f"{rel} {MESSAGES[integrity]}",
                }
            )
        result[kind] = info

    pending = session.repo.progress_changes(docs.progress)
    result["progress"]["pending_modules"] = sorted(pending)
    if pending:
        result["progress"]["stale"] = True
        warnings.append(
            {
                "code": "formal_documents_may_be_stale",
                "message": f"{len(pending)} 个模块的运行失效后尚无进度正文更新记录，请核对",
                "since_revision": max(pending.values()),
            }
        )
    result["possibly_stale"] = bool(warnings)
    return result, warnings
