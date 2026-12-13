"""Project discovery, initialisation and status summary."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import SCHEMA_VERSION, __version__
from ..core.errors import ConflictError, NotFoundError, SafetyError
from ..core.ids import new_id, now_iso
from ..core.paths import resolve_project_path
from ..core.policy import template_config_text
from ..runtime import CONFIG_FILE, STATE_DB, STATE_DIR, Session, find_project_root
from ..storage.database import Database

SUB_DIRS = ("plans", "checkpoints", "trash")
RULES_FILE = "AGENTS.md"
LEGACY_RULES_FILE = "agent.md"


def rules_filename(root: Path) -> str:
    """Only fall back when the preferred path is absent, never on an unsafe path."""
    for name in (RULES_FILE, LEGACY_RULES_FILE):
        path = resolve_project_path(root, name)
        if path.exists():
            if not path.is_file():
                raise SafetyError("项目规则必须是普通文件", details={"path": name})
            return name
    return RULES_FILE


def _check_writable_root(root: Path) -> None:
    if root.exists() and not root.is_dir():
        raise SafetyError("目标根路径不是目录", details={"path": str(root)})


def preview_init(root: Path) -> dict[str, Any]:
    _check_writable_root(root)
    config = root / CONFIG_FILE
    db_path = root / STATE_DIR / STATE_DB
    actions: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    if config.exists():
        if config.read_text(encoding="utf-8").strip():
            conflicts.append({"path": CONFIG_FILE, "reason": "已存在非空配置文件，不会被覆盖"})
        else:
            actions.append({"path": CONFIG_FILE, "action": "write_empty_config"})
    else:
        actions.append({"path": CONFIG_FILE, "action": "create"})

    if db_path.exists():
        conflicts.append({"path": f"{STATE_DIR}/{STATE_DB}", "reason": "状态数据库已存在"})
    else:
        actions.append({"path": f"{STATE_DIR}/{STATE_DB}", "action": "create"})

    for name in SUB_DIRS:
        rel = f"{STATE_DIR}/{name}"
        if not (root / rel).exists():
            actions.append({"path": rel, "action": "mkdir"})

    existing = sorted(
        p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")
    ) if root.exists() else []
    return {
        "root": str(root),
        "actions": actions,
        "conflicts": conflicts,
        "existing_top_level_dirs": existing,
        "note": "init 只创建 BioFlow 自身配置与状态；不会创建、改名或移动任何一级分析模块",
    }


def init_project(
    root: Path,
    *,
    name: str | None = None,
    profile: str | None = None,
    language: str = "zh-CN",
    dry_run: bool = False,
    actor: str = "user",
    write_agent_snippet: bool = False,
) -> dict[str, Any]:
    root = root.expanduser()
    if not root.is_absolute():
        root = root.resolve()
    preview = preview_init(root)

    if dry_run:
        return {"dry_run": True, **preview, "blocked": bool(preview["conflicts"])}

    if find_project_root(root) == root:
        return {
            "already_initialized": True,
            "root": str(root),
            "note": "项目已初始化，本次未修改任何文件",
            "actions": [],
        }

    if preview["conflicts"]:
        raise ConflictError(
            "项目已包含 BioFlow 配置或状态数据库",
            details={"conflicts": preview["conflicts"]},
            recovery_hint="如需重新初始化，请先自行备份并移走 bioflow.yaml 与 .bioflow/",
        )

    root.mkdir(parents=True, exist_ok=True)
    project_name = name or root.name
    config_path = root / CONFIG_FILE
    if not config_path.exists():
        config_path.write_text(
            template_config_text(project_name, language=language, profile=profile),
            encoding="utf-8",
        )
    state_dir = root / STATE_DIR
    for sub in SUB_DIRS:
        (state_dir / sub).mkdir(parents=True, exist_ok=True)
    # keep trash out of git-style tooling and make intent explicit
    (state_dir / "trash" / ".gitignore").write_text("*\n!.gitignore\n", encoding="utf-8")

    created_paths = [CONFIG_FILE, f"{STATE_DIR}/{STATE_DB}"]
    project_id = new_id()
    db = Database.create(state_dir / STATE_DB, project_id=project_id, name=project_name)
    try:
        with db.write() as tx:
            tx.event(
                action="project_initialized",
                actor=actor,
                interface="cli",
                target_type="project",
                target_id=project_id,
                payload={
                    "name": project_name,
                    "profile": profile,
                    "bioflow_version": __version__,
                    "created_paths": created_paths,
                },
            )
    finally:
        db.close()

    if write_agent_snippet:
        snippet = root / "AGENTS.bioflow.md"
        if not snippet.exists():
            from ..core.policy import read_package_template

            snippet.write_text(
                read_package_template(RULES_FILE), encoding="utf-8"
            )

    return {
        "already_initialized": False,
        "root": str(root),
        "project_id": project_id,
        "name": project_name,
        "created_paths": created_paths,
        "preserved": [p for p in (RULES_FILE, LEGACY_RULES_FILE) if (root / p).exists()],
        "note": "未创建任何一级分析模块；请用 bioflow module register 登记已有目录",
    }


def project_status(session: Session, *, module_id: str | None = None) -> dict[str, Any]:
    repo = session.repo
    meta = repo.meta()

    modules = repo.modules()
    if module_id:
        try:
            modules = [repo.module(module_id)]
        except NotFoundError:
            raise

    runs = repo.runs()
    nodes = repo.nodes()

    module_rows = []
    for module in modules:
        module_nodes = [n for n in nodes if n["module_id"] == module["id"]]
        node_ids = {n["id"] for n in module_nodes}
        module_runs = [r for r in runs if r["node_id"] in node_ids]
        module_rows.append(
            {
                **module,
                "nodes": len(module_nodes),
                "runs": len(module_runs),
                "valid_runs": sum(1 for r in module_runs if r["validity"] == "valid"),
                "invalidated_runs": sum(
                    1 for r in module_runs if r["validity"] == "invalidated"
                ),
            }
        )

    branches = []
    for branch in repo.branches():
        tips = repo.tips(branch["id"])
        tip_runs = repo.runs(ids=tips) if tips else []
        usable = all(
            r["execution_status"] == "succeeded" and r["validity"] == "valid" for r in tip_runs
        ) if tip_runs else False
        branches.append(
            {
                "id": branch["id"],
                "name": branch["name"],
                "status": branch["status"],
                "tips": tips,
                "usable": usable,
                "module_id": branch["module_id"],
            }
        )

    artifacts = repo.artifacts()
    by_storage: dict[str, int] = {}
    for artifact in artifacts:
        by_storage[artifact["storage_status"]] = by_storage.get(artifact["storage_status"], 0) + 1

    warnings: list[dict[str, Any]] = []
    invalidated = [r for r in runs if r["validity"] == "invalidated"]
    if invalidated:
        warnings.append(
            {
                "code": "invalidated_runs_present",
                "message": f"{len(invalidated)} 个运行已失效，其结论不进入默认上下文",
            }
        )
    unverified = [r for r in runs if r["validity"] == "unknown"]
    if unverified:
        warnings.append(
            {
                "code": "unverified_runs_present",
                "message": f"{len(unverified)} 个运行尚未验证有效性",
            }
        )
    missing = [a for a in artifacts if a["storage_status"] == "missing"]
    if missing:
        warnings.append(
            {"code": "missing_artifacts", "message": f"{len(missing)} 个成果文件缺失"}
        )
    pending_plans = repo.plans(status="prepared")
    if pending_plans:
        warnings.append(
            {
                "code": "pending_plans",
                "message": f"{len(pending_plans)} 个待确认计划未应用",
                "plan_ids": [p["id"] for p in pending_plans],
            }
        )

    documents = _document_state(session, warnings)

    return {
        "project": {
            "project_id": meta["project_id"],
            "name": meta["name"],
            "root": str(session.root),
            "revision": meta["revision"],
            "schema_version": meta["schema_version"],
            "bioflow_version": __version__,
            "created_at": meta["created_at"],
            "profile": session.policy.project.profile,
            "language": session.policy.project.language,
        },
        "modules": module_rows,
        "counts": {
            "modules": len(module_rows),
            "nodes": len(nodes),
            "runs": len(runs),
            "valid_runs": sum(1 for r in runs if r["validity"] == "valid"),
            "invalidated_runs": len(invalidated),
            "unverified_runs": len(unverified),
            "artifacts": len(artifacts),
            "artifacts_by_storage": by_storage,
            "branches": len(branches),
        },
        "branches": branches,
        "documents": documents,
        "warnings": warnings,
    }


def _document_state(session: Session, warnings: list[dict[str, Any]]) -> dict[str, Any]:
    policy = session.policy
    result: dict[str, Any] = {}
    for kind, rel in (
        ("progress", policy.documents.progress),
        ("parameters", policy.documents.parameters),
    ):
        path = session.root / rel
        info: dict[str, Any] = {"path": rel, "exists": path.exists()}
        if path.exists():
            info["size"] = path.stat().st_size
            latest = session.repo.latest_document_export(kind, rel)
            info["last_bioflow_update"] = latest["timestamp"] if latest else None
            if latest is None:
                info["note"] = "尚无 BioFlow 显式更新记录"
            else:
                info["stale"] = False
        result[kind] = info
    # a formal document older than the most recent invalidation is potentially stale
    events = session.repo.events(limit=200)
    last_invalidation = next(
        (e for e in events if e["action"] == "cascade_invalidate"), None
    )
    if last_invalidation:
        result["possibly_stale"] = True
        warnings.append(
            {
                "code": "formal_documents_may_be_stale",
                "message": "发生失效后正式进度文档未自动修改；如需更新请显式执行 progress preview/apply",
                "since_revision": last_invalidation["revision"],
            }
        )
    return result


def require_session(path: str | None = None) -> Session:
    """Small helper used by CLI to open a session from ``--project``."""
    return Session.open(project=path)


def schema_info() -> dict[str, Any]:
    return {"bioflow_version": __version__, "schema_version": SCHEMA_VERSION, "now": now_iso()}
