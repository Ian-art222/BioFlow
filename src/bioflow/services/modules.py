"""Module registration and standard sub-directory preparation.

BioFlow never creates, renames or moves a top-level analysis module: the user
owns the research layout. ``module prepare`` only fills in the four standard
sub-directories inside a module the user already registered.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core.errors import ConflictError, NotFoundError, SafetyError, UsageError
from ..core.paths import normalize_relpath, resolve_project_path
from ..runtime import Session
from ..storage.repositories import Repository


def register_module(
    session: Session,
    *,
    path: str,
    name: str | None = None,
    profile: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    rel = normalize_relpath(path)
    if "/" in rel:
        raise UsageError(
            "只允许登记一级模块目录",
            details={"path": rel},
            recovery_hint="例如 bioflow module register '1.数据质控'",
        )
    if rel.startswith("."):
        raise SafetyError("不能登记隐藏目录为模块", details={"path": rel})
    if session.bundle.is_protected(rel):
        raise SafetyError(
            "受保护目录不能登记为分析模块",
            details={"path": rel, "protected": session.protected_paths()},
        )
    target = resolve_project_path(session.root, rel, allow_metadata=False)
    if not target.exists():
        raise NotFoundError(
            "模块目录不存在；BioFlow 不会代为创建一级模块",
            details={"path": rel},
            recovery_hint="请先用 mkdir 建立目录，或检查路径拼写",
        )
    if not target.is_dir():
        raise UsageError("模块必须是目录", details={"path": rel})

    existing = session.repo.module_by_relpath(rel)
    if existing:
        return {"module": existing, "already_registered": True, "dry_run": dry_run}

    payload = {
        "module": {
            "name": name or target.name,
            "relpath": rel,
            "profile": profile,
        },
        "dry_run": dry_run,
    }
    if dry_run:
        payload["action"] = "would_register"
        return payload

    with session.write() as tx:
        repo = Repository(tx.conn)
        module_id = repo.insert_module(name=name or target.name, relpath=rel, profile=profile)
        session.event(
            tx,
            "module_registered",
            target_type="module",
            target_id=module_id,
            payload={"relpath": rel, "name": name or target.name, "profile": profile},
        )
        module = repo.module(module_id)
    return {"module": module, "already_registered": False, "dry_run": False}


def prepare_module(session: Session, *, module_id: str, dry_run: bool = False) -> dict[str, Any]:
    repo = session.repo
    module = repo.module(module_id)
    policy = session.bundle.applicable_to(module)
    base = resolve_project_path(session.root, module["relpath"])
    if not base.is_dir():
        raise NotFoundError(
            "模块目录已不存在", details={"module_id": module_id, "path": module["relpath"]}
        )
    wanted = {
        "script": policy.directories.script,
        "figure": policy.directories.figure,
        "table": policy.directories.table,
        "result": policy.directories.result,
    }
    actions = []
    for kind, sub in wanted.items():
        rel = f"{module['relpath']}/{sub}"
        target = session.root.joinpath(*Path(rel).parts)
        if not _is_inside(base, target):
            raise SafetyError("子目录逃逸模块目录", details={"path": rel})
        if target.exists():
            actions.append({"path": rel, "action": "exists", "kind": kind})
        else:
            actions.append({"path": rel, "action": "create", "kind": kind})

    if dry_run:
        return {"module_id": module_id, "dry_run": True, "actions": actions}

    created = []
    for action in actions:
        if action["action"] != "create":
            continue
        (session.root / action["path"]).mkdir(parents=True, exist_ok=True)
        created.append(action["path"])
    if created:
        with session.write() as tx:
            session.event(
                tx,
                "module_prepared",
                target_type="module",
                target_id=module_id,
                payload={"created": created},
            )
    return {"module_id": module_id, "dry_run": False, "created": created, "actions": actions}


def _is_inside(base: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def list_modules(session: Session) -> list[dict[str, Any]]:
    repo = session.repo
    nodes = repo.nodes()
    runs = repo.runs()
    counts: dict[str, dict[str, int]] = {}
    node_module = {n["id"]: n["module_id"] for n in nodes}
    for run in runs:
        mid = node_module.get(run["node_id"])
        if not mid:
            continue
        bucket = counts.setdefault(mid, {"runs": 0, "valid": 0, "invalidated": 0})
        bucket["runs"] += 1
        if run["validity"] == "valid":
            bucket["valid"] += 1
        elif run["validity"] == "invalidated":
            bucket["invalidated"] += 1
    result = []
    for module in repo.modules():
        bucket = counts.get(module["id"], {"runs": 0, "valid": 0, "invalidated": 0})
        result.append({**module, **bucket, "nodes": sum(1 for n in nodes if n["module_id"] == module["id"])})
    return result


def resolve_module(session: Session, ref: str) -> dict[str, Any]:
    """Resolve a module by id, exact name or relative path."""
    repo = session.repo
    for module in repo.modules():
        if ref in (module["id"], module["name"], module["relpath"]):
            return module
    candidate = repo.module_by_relpath(ref)
    if candidate:
        return candidate
    raise NotFoundError(
        "找不到模块，请使用 module id、名称或相对路径",
        details={"ref": ref, "known": [m["relpath"] for m in repo.modules()]},
    )


def ensure_module_exists(session: Session, module_id: str) -> dict[str, Any]:
    module = session.repo.module(module_id)
    if not resolve_project_path(session.root, module["relpath"]).exists():
        raise ConflictError(
            "模块目录在磁盘上不存在",
            details={"module_id": module_id, "relpath": module["relpath"]},
        )
    return module
