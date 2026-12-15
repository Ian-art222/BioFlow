"""Opt-in, offline layout for a project with its own BioFlow code and skills."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Any

from .. import __version__
from ..core.errors import BioFlowError, ConflictError, SafetyError
from ..core.ids import canonical_json
from ..core.paths import resolve_project_path
from ..runtime import CONFIG_FILE, STATE_DB, STATE_DIR, Session, find_project_root
from .project import LEGACY_RULES_FILE, RULES_FILE, init_project, preview_init, rules_filename

DATA_DIRS = ("RawData", "Metadata", "Genome", "Annotation", "Reference")
SKILLS = ("project", "analysis", "scripts", "naming", "figures", "tables", "documents")


def _assets() -> dict[str, bytes]:
    package = Path(__file__).resolve().parents[1]
    skills = package / "bundled_skills"
    license_file = package / "BioFlow.LICENSE"
    if package.parent.name == "BioFlow" and (package.parent / "VERSION").is_file():
        license_file = package.parent / "LICENSE"
    elif not skills.is_dir():
        skills = package.parents[1] / "skills"
        license_file = package.parents[1] / "LICENSE"
    files = {
        RULES_FILE: (package / "templates" / RULES_FILE).read_bytes(),
        "BioFlow/__main__.py": (package / "templates/project_entry.py").read_bytes(),
        "BioFlow/LICENSE": license_file.read_bytes(),
        "BioFlow/VERSION": f"{__version__}\n".encode(),
        ".gitignore": b"/Database/\n/.bioflow/\n__pycache__/\n",
    }
    for name in SKILLS:
        for filename in ("SKILL.md", "agents/openai.yaml"):
            rel = f"bioflow-{name}/{filename}"
            content = (skills / rel).read_bytes()
            files[f"Bio-skill/{rel}"] = content
            # Retain pristine defaults so a local repair never propagates project edits.
            files[f"BioFlow/bioflow/bundled_skills/{rel}"] = content
    for pattern in (
        "*.py",
        "storage/migrations/*.sql",
        "web/*.html",
        "web/*.css",
        "web/*.js",
        "templates/*.md",
        "templates/*.html",
        "templates/*.txt",
        "templates/*.yaml",
        "templates/profiles/*.yaml",
    ):
        for path in package.glob(pattern):
            files[f"BioFlow/bioflow/{path.relative_to(package)}"] = path.read_bytes()
    for folder in (
        "cli",
        "core",
        "mcp",
        "services",
        "storage",
        "storage/migrations",
        "templates",
        "web",
    ):
        for path in (package / folder).glob("*.py"):
            files[f"BioFlow/bioflow/{folder}/{path.name}"] = path.read_bytes()
    return files


MANIFEST = "BioFlow/MANIFEST.json"


def workspace_assets() -> dict[str, bytes]:
    files = _assets()
    inventory = {
        rel: sha256(content).hexdigest()
        for rel, content in files.items()
        if rel.startswith("BioFlow/")
    }
    files[MANIFEST] = canonical_json(inventory).encode()
    return files


def init_workspace(root: Path, *, dry_run: bool = False, **options: Any) -> dict[str, Any]:
    root = root.expanduser().resolve()
    for rel in (
        CONFIG_FILE,
        f"{STATE_DIR}/{STATE_DB}",
        f"{STATE_DIR}/trash/.gitignore",
        f"{STATE_DIR}/lock",
    ):
        resolve_project_path(root, rel, allow_metadata=True)
    initialized = find_project_root(root) == root
    if not initialized and (root / CONFIG_FILE).exists():
        raise ConflictError("目标已有独立配置文件，不能用通用模板覆盖")
    if not initialized and (root / STATE_DIR).exists():
        raise ConflictError("目标已有未完成的 BioFlow 状态目录，请先核对项目")
    preview = preview_init(root) if not initialized else {"actions": [], "conflicts": []}
    try:
        files = workspace_assets()
    except OSError as exc:
        raise BioFlowError(
            "BioFlow 安装缺少模板或技能文件，请使用完整安装", details={"file": exc.filename}
        ) from exc
    dirs = {f"Database/{sub}" for sub in DATA_DIRS}
    for rel in [*files, *dirs]:
        dirs.update(str(p) for p in Path(rel).parents if p != Path("."))
    pending = []
    preserved = []
    if rules_filename(root) == LEGACY_RULES_FILE:
        # A new default would hide the user's existing project rules.
        del files[RULES_FILE]
        preserved.append(LEGACY_RULES_FILE)
    conflicts = preview["conflicts"]
    program = resolve_project_path(root, "BioFlow")
    if program.is_dir() and any(program.iterdir()) and not (program / "VERSION").is_file():
        conflicts.append({"path": "BioFlow", "reason": "已有非空目录，不能与本地程序副本混用"})
    for rel in [*sorted(dirs), "BioFlow/VERSION", *sorted(files.keys() - {"BioFlow/VERSION"})]:
        target = resolve_project_path(root, rel)
        if not target.exists():
            pending.append(rel)
        elif not (target.is_dir() if rel in dirs else target.is_file()):
            conflicts.append({"path": rel, "reason": "已有路径类型冲突"})
        elif (
            rel not in dirs
            and rel.startswith("BioFlow/")
            and (target.stat().st_size != len(files[rel]) or target.read_bytes() != files[rel])
        ):
            conflicts.append({"path": rel, "reason": "本地程序版本或内容不同，不混合安装"})
        else:
            preserved.append(rel)
    if dry_run:
        return {
            "dry_run": True,
            "root": str(root),
            "blocked": bool(conflicts),
            "conflicts": conflicts,
            "preserved": preserved,
            "actions": preview["actions"]
            + [{"path": rel, "action": "mkdir" if rel in dirs else "create"} for rel in pending],
            "note": "保留既有规则、技能和原始数据，不创建一级分析模块",
        }
    if conflicts:
        raise ConflictError("项目布局存在冲突，未执行初始化", details={"conflicts": conflicts})
    result = init_project(root, **options)
    with Session.open(project=root, actor=options.get("actor")) as session:
        if any(
            m["relpath"] in {"BioFlow", "Bio-skill", "Database"} for m in session.repo.modules()
        ):
            raise SafetyError("项目基础目录已登记为分析模块，无法安全补充布局")
        if pending:
            with session.write() as tx:
                for rel in pending:
                    target = resolve_project_path(root, rel)
                    if rel in dirs:
                        target.mkdir()
                    else:
                        with target.open("xb") as stream:
                            stream.write(files[rel])
                session.event(
                    tx,
                    "workspace_initialized",
                    target_type="project",
                    target_id=session.project_id,
                    payload={"version": __version__, "created_paths": pending},
                )
        result.update(
            project_id=session.project_id,
            preserved=preserved,
            created_paths=result.get("created_paths", []) + pending,
            note="项目布局已就绪，已有文件保持不变",
        )
    return result
