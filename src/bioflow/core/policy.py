"""Project policy: defaults, project overrides, module profiles.

Merge order (TDD 4.2): built-in defaults -> project profile -> project config.
Conflicts are resolved in favour of the *stricter* safety rule: a module rule can
never un-protect a path that the project protects.
"""

from __future__ import annotations

import copy
from importlib import resources
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .errors import ValidationFailure
from .paths import is_protected

DEFAULT_POLICY: dict[str, Any] = {
    "schema_version": 1,
    "project": {"name": "untitled-project", "language": "zh-CN", "profile": None},
    "directories": {
        "database": "Database",
        "script": "1.Script",
        "figure": "2.Figure",
        "table": "3.Table",
        "result": "4.Result",
        "protected": ["Database"],
        "auto_create_top_level_modules": False,
    },
    "documents": {
        "progress": "Project_Progress.txt",
        "parameters": "Project_Parameters.txt",
        "progress_template": "Database/Project_Progress_example.txt",
        "parameters_template": "Database/Project_Parameters_example.txt",
        "auto_update_progress": False,
        "auto_record_confirmed_parameter_events": True,
    },
    "script": {
        "comment_language": "zh-CN",
        "numbered_sections": True,
        "prefer_existing_tools": True,
        "refactoring_syntax_check_only": True,
    },
    "figure": {
        "formats": ["pdf", "tif"],
        "dpi": 300,
        "font": "Arial",
        "min_font_pt": 6,
        "title": False,
        "bilingual_legend": True,
    },
    "table": {
        "format": "xlsx",
        "font": "Times New Roman",
        "font_pt": 12,
        "first_row_english_title": True,
        "freeze_panes": False,
        "auto_filter": False,
    },
    "resources": {"max_threads": 64, "max_memory_gb": 500},
    "context": {"max_chars": 10000, "top_k": 5, "include_history_by_default": False},
    "cleanup": {
        "archive_enabled": True,
        "permanent_delete_enabled": False,
        "allow_external_paths": False,
        "protect_unknown_references": True,
    },
    "validators": {"strict_naming": True, "check_tiff_dpi": False},
}


def _check_rel(value: str, field: str) -> str:
    text = value.replace("\\", "/").strip()
    pure = PurePosixPath(text)
    if not text or pure.is_absolute() or any(p == ".." for p in pure.parts):
        raise ValueError(f"{field} 必须是项目内相对路径: {value!r}")
    return text


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectSection(_Section):
    name: str = "untitled-project"
    language: str = "zh-CN"
    profile: str | None = None
    write_lock_timeout_s: int = Field(5, ge=1, le=300, strict=True)


class DirectoriesSection(_Section):
    database: str = "Database"
    script: str = "1.Script"
    figure: str = "2.Figure"
    table: str = "3.Table"
    result: str = "4.Result"
    protected: list[str] = Field(default_factory=lambda: ["Database"])
    auto_create_top_level_modules: bool = False
    source_root: str | None = None

    @field_validator("source_root")
    @classmethod
    def _source_root(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if (
            not value.startswith("/")
            or value.startswith("//")
            or value == "/"
            or "\\" in value
            or not value.isprintable()
            or ".." in PurePosixPath(value).parts
            or PurePosixPath(value).as_posix() != value
        ):
            raise ValueError("source_root 需要规范的原项目绝对目录，不允许根目录、点段或尾部斜杠")
        return value

    @field_validator("database", "script", "figure", "table", "result")
    @classmethod
    def _rel(cls, value: str) -> str:
        return _check_rel(value, "directories")

    @field_validator("protected")
    @classmethod
    def _prot(cls, value: list[str]) -> list[str]:
        return [_check_rel(item, "directories.protected") for item in value]


class DocumentsSection(_Section):
    progress: str = "Project_Progress.txt"
    parameters: str = "Project_Parameters.txt"
    progress_template: str = "Database/Project_Progress_example.txt"
    parameters_template: str = "Database/Project_Parameters_example.txt"
    # 一级章节标题的匹配关键字；真实项目模板结构不同时在这里显式配置，
    # 而不是让程序猜测。默认值与内置模板一致。
    progress_summary_heading: str = "进度模块速览"
    progress_records_heading: str = "模块分析记录"
    progress_module_level: Literal[2, 3] = 2
    parameters_module_level: Literal[2, 3] = 2
    auto_update_progress: bool = False
    auto_record_confirmed_parameter_events: bool = True


class ScriptSection(_Section):
    comment_language: str = "zh-CN"
    numbered_sections: bool = True
    prefer_existing_tools: bool = True
    refactoring_syntax_check_only: bool = True


class FigureSection(_Section):
    formats: list[str] = Field(default_factory=lambda: ["pdf", "tif"])
    dpi: int = 300
    font: str = "Arial"
    min_font_pt: int = 6
    title: bool = False
    bilingual_legend: bool = True


class TableSection(_Section):
    format: str = "xlsx"
    font: str = "Times New Roman"
    font_pt: int = 12
    first_row_english_title: bool = True
    freeze_panes: bool = False
    auto_filter: bool = False


class ResourcesSection(_Section):
    max_threads: int = 64
    max_memory_gb: int = 500


class ContextSection(_Section):
    max_chars: int = 10000
    top_k: int = 5
    include_history_by_default: bool = False


class CleanupSection(_Section):
    archive_enabled: bool = True
    permanent_delete_enabled: bool = False
    allow_external_paths: bool = False
    protect_unknown_references: bool = True


class ValidatorsSection(_Section):
    strict_naming: bool = True
    check_tiff_dpi: bool = False


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    project: ProjectSection = Field(default_factory=ProjectSection)
    directories: DirectoriesSection = Field(default_factory=DirectoriesSection)
    documents: DocumentsSection = Field(default_factory=DocumentsSection)
    script: ScriptSection = Field(default_factory=ScriptSection)
    figure: FigureSection = Field(default_factory=FigureSection)
    table: TableSection = Field(default_factory=TableSection)
    resources: ResourcesSection = Field(default_factory=ResourcesSection)
    context: ContextSection = Field(default_factory=ContextSection)
    cleanup: CleanupSection = Field(default_factory=CleanupSection)
    validators: ValidatorsSection = Field(default_factory=ValidatorsSection)


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class PolicyBundle:
    """Loaded, validated policy plus provenance for ``config show``."""

    def __init__(self, raw: dict[str, Any], policy: Policy, sources: list[str]) -> None:
        self.raw = raw
        self.base = policy
        self.sources = sources

    def for_profile(self, profile: str | None) -> Policy:
        if not profile:
            return self.base
        profiles = self.raw.get("profiles") or {}
        if profile not in profiles:
            return self.base
        merged = deep_merge(self.raw, profiles[profile])
        merged.pop("profiles", None)
        try:
            return Policy.model_validate(merged)
        except ValidationError as exc:
            raise ValidationFailure(
                f"profile {profile!r} 配置无效",
                details={"errors": exc.errors(include_url=False)},
            ) from exc

    def applicable_to(self, module: dict | None) -> Policy:
        if module is None:
            return self.base
        return self.for_profile(module.get("profile") or self.base.project.profile)

    def protected_paths(self, module: dict | None = None) -> list[str]:
        policy = self.applicable_to(module)
        paths = set(policy.directories.protected)
        paths.update({"BioFlow", "Bio-skill", "Database"})
        paths.update(self.base.directories.protected)  # never un-protect
        return sorted(paths)

    def is_protected(self, relpath: str, module: dict | None = None) -> bool:
        return is_protected(relpath, self.protected_paths(module))


def load_raw_config(root: Path) -> tuple[dict[str, Any], list[str]]:
    config_path = root / "bioflow.yaml"
    sources = ["builtin:defaults"]
    if not config_path.exists():
        return {}, sources
    try:
        text = config_path.read_text(encoding="utf-8")
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ValidationFailure(
            "bioflow.yaml 解析失败",
            details={"path": str(config_path), "error": str(exc)},
        ) from exc
    if not isinstance(data, dict):
        raise ValidationFailure("bioflow.yaml 顶层必须是映射", details={"path": str(config_path)})
    sources.append("project:bioflow.yaml")
    return data, sources


def load_policy(root: Path) -> PolicyBundle:
    raw, sources = load_raw_config(root)
    unknown = set(raw) - set(DEFAULT_POLICY) - {"profiles"}
    if unknown:
        raise ValidationFailure(
            "bioflow.yaml 包含未知配置段",
            details={"unknown": sorted(unknown), "allowed": sorted(set(DEFAULT_POLICY))},
        )
    merged = deep_merge(DEFAULT_POLICY, raw)
    merged.pop("profiles", None)
    try:
        policy = Policy.model_validate(merged)
    except ValidationError as exc:
        raise ValidationFailure(
            "bioflow.yaml 配置校验失败",
            details={"errors": exc.errors(include_url=False)},
        ) from exc
    return PolicyBundle(deep_merge(DEFAULT_POLICY, raw), policy, sources)


def template_config_text(name: str, language: str = "zh-CN", profile: str | None = None) -> str:
    data = copy.deepcopy(DEFAULT_POLICY)
    data["project"] = {"name": name, "language": language, "profile": profile}
    header = (
        "# BioFlow 项目规范（由 bioflow init 生成，可手工编辑）\n"
        "# 参考 docs/TDD.md 4.2 节；未知配置段会被拒绝，避免拼写错误被静默忽略。\n"
    )
    return header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def read_package_template(relpath: str) -> str:
    return resources.files("bioflow.templates").joinpath(relpath).read_text(encoding="utf-8")
