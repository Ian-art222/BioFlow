"""Formal progress / parameter documents.

BioFlow never rewrites ``Project_Progress.txt`` implicitly, and it refuses to
guess a structure it cannot parse. The only supported shape is the one described
in the PRD:

    # 进度模块速览
    # 模块分析记录
      ## <模块名>
      ... 该模块的分析记录 ...

Updates are previewed as a unified diff, bound to the original SHA-256 and the
project revision, and written with a temp file + atomic replace.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import tempfile
from pathlib import Path
from typing import Any

from ..core.errors import ConflictError, NotFoundError, SafetyError, ValidationFailure
from ..core.ids import now_iso
from ..core.models import ProgressUpdateSpec
from ..core.paths import resolve_project_path
from ..runtime import Session
from ..storage.repositories import Repository


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _find_h1(lines: list[str], keyword: str) -> int | None:
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("# ") and keyword in stripped:
            return index
    return None


def _section_end(lines: list[str], start: int) -> int:
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("# "):
            return index
    return len(lines)


def load_document(session: Session, relpath: str) -> tuple[Path, str]:
    path = session.root / relpath
    if not path.exists():
        raise NotFoundError(
            "正式文档不存在",
            details={"path": relpath},
            recovery_hint="请先按项目模板创建文档，或使用 --adopt-template 显式采用内置格式",
        )
    try:
        return path, path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationFailure("正式文档不是 UTF-8 文本", details={"path": relpath}) from exc


def _module_heading_index(lines: list[str], start: int, end: int, module: dict[str, Any]) -> int | None:
    titles = {f"## {module['name']}", f"## {module['relpath']}"}
    matches = [i for i in range(start, end) if lines[i].strip() in titles]
    if len(matches) > 1:
        raise ValidationFailure("模块标题重复，无法唯一定位")
    return matches[0] if matches else None


def _update_summary(lines: list[str], start: int, end: int, module: dict[str, Any], value: str) -> None:
    row = value.strip()
    if not row or len(row.splitlines()) != 1:
        raise ValidationFailure("速览必须为单行非空文本")
    names = {module["name"], module["relpath"]}
    indices = [i for i in range(start, end) if lines[i].strip()]
    if any("|" in lines[i] for i in indices):
        def cells(line: str) -> list[str]:
            line = line.strip()
            if not line.startswith("|") or not line.endswith("|"):
                raise ValidationFailure("速览表格需使用完整的竖线分隔行")
            fields = [v.strip() for v in line[1:-1].split("|")]
            if len(fields) != 5:
                raise ValidationFailure("速览表格应为五列")
            return fields

        rows = [cells(lines[i]) for i in indices]
        if (len(rows) < 2 or rows[0] != ["模块", "分析内容", "状态", "最近更新", "主要结果"]
                or not all(re.fullmatch(r":?-{3,}:?", v) for v in rows[1])):
            raise ValidationFailure("无法识别进度速览表头或分隔行")
        if cells(row)[0] not in names:
            raise ValidationFailure("新行首列必须对应指定模块")
        targets = [i for i, values in zip(indices[2:], rows[2:], strict=True) if values[0] in names]
        if len(targets) > 1:
            raise ValidationFailure("速览存在多条同名模块记录")
        if targets:
            lines[targets[0]] = row + "\n"
        else:
            lines.insert(indices[-1] + 1, row + "\n")
        return

    if "|" in row:
        raise ValidationFailure("现有速览未使用表格，不允许混用表格和列表")
    targets = [i for i in indices if re.split(r"[：:]", lines[i].strip().lstrip("-* "), maxsplit=1)[0].strip() in names]
    if len(targets) > 1:
        raise ValidationFailure("速览存在多条同名模块记录")
    if targets:
        original = lines[targets[0]].lstrip()
        bullet = original[:2] if original.startswith(("- ", "* ")) else ""
        lines[targets[0]] = f"{bullet}{module['name']}：{row}\n"
    else:
        lines.insert(indices[-1] + 1 if indices else start, f"- {module['name']}：{row}\n")


def _build_new_text(
    text: str,
    module: dict[str, Any],
    summary_line: str | None,
    section_lines: list[str],
    *,
    summary_title: str,
    records_title: str,
) -> tuple[str, dict[str, Any]]:
    lines = text.splitlines(keepends=True)
    summary_start = _find_h1(lines, summary_title)
    records_start = _find_h1(lines, records_title)
    if summary_start is None or records_start is None:
        raise ValidationFailure(
            "无法识别正式进度文档结构",
            details={
                "expected_sections": [f"# {summary_title}", f"# {records_title}"],
                "found": [
                    line.strip()
                    for line in lines
                    if line.strip().startswith("# ") and line.strip()
                ][:10],
            },
            recovery_hint="BioFlow 不猜测格式；请补齐两个一级章节，或由用户手工更新该文件",
        )
    if summary_start > records_start:
        raise ValidationFailure("正式进度文档章节顺序异常（速览应位于记录之前）")

    info: dict[str, Any] = {"summary_updated": False, "section_created": False}
    summary_end = _section_end(lines, summary_start)
    if summary_line is not None:
        _update_summary(lines, summary_start + 1, summary_end, module, summary_line)
        info["summary_updated"] = True

    # records section (recompute boundaries after possible insert)
    records_start = _find_h1(lines, records_title)
    assert records_start is not None
    records_end = _section_end(lines, records_start)
    heading_index = _module_heading_index(lines, records_start + 1, records_end, module)
    if not section_lines:
        info["section_created"] = heading_index is None
        return "".join(lines), info
    if any(re.match(r"^#{1,2}(?:\s|$)", part.strip()) for line in section_lines for part in line.splitlines()):
        raise ValidationFailure("模块正文不能包含一级或二级标题")
    body = [line if line.endswith("\n") else line + "\n" for line in section_lines]
    if heading_index is not None:
        body_start = heading_index + 1
        body_end = records_end
        for index in range(body_start, records_end):
            stripped = lines[index].strip()
            if stripped.startswith("## ") and not stripped.startswith("### "):
                body_end = index
                break
            if stripped.startswith("# "):
                body_end = index
                break
        original_body = lines[body_start:body_end]
        keep_blank = 1 if original_body and not original_body[0].strip() else 0
        lines[body_start:body_end] = (["\n"] if keep_blank else []) + body
    else:
        insert_at = records_end
        while insert_at > records_start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        block = [f"\n## {module['name']}\n\n", *body]
        lines[insert_at:insert_at] = block
        info["section_created"] = True
    return "".join(lines), info


def preview_progress(session: Session, spec: ProgressUpdateSpec) -> dict[str, Any]:
    repo = session.repo
    module = repo.module(spec.module_id)
    if spec.summary_line is None and not spec.section_lines:
        raise ValidationFailure(
            "没有可写入的内容",
            recovery_hint="请提供 summary_line（速览）和/或 section_lines（模块记录）",
        )
    policy = session.policy
    path, text = load_document(session, policy.documents.progress)
    new_text, info = _build_new_text(
        text,
        module,
        spec.summary_line,
        spec.section_lines,
        summary_title=policy.documents.progress_summary_heading,
        records_title=policy.documents.progress_records_heading,
    )
    diff = "".join(
        difflib.unified_diff(
            text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{policy.documents.progress}",
            tofile=f"b/{policy.documents.progress}",
        )
    )
    warnings: list[str] = []
    if new_text == text:
        warnings.append("内容没有变化，apply 不会写入")
    if not policy.documents.auto_update_progress:
        warnings.append("是否更新正式进度必须由用户显式确认；自动流程不会写入")
    other_modules = [
        line.strip()[3:].strip()
        for line in text.splitlines()
        if line.strip().startswith("## ")
    ]
    return {
        "document": policy.documents.progress,
        "module_id": module["id"],
        "module": module["name"],
        "diff": diff,
        "changed": new_text != text,
        "sha256": _sha256(text),
        "size": len(text),
        "base_revision": session.revision,
        "module_block_found": not info["section_created"],
        "module_sections": other_modules,
        "warnings": warnings,
        "new_text": new_text,
    }


def inspect_progress(session: Session) -> dict[str, Any]:
    """Read-only structure report: helps adapt a real template without guessing."""
    policy = session.policy
    relpath = policy.documents.progress
    path = session.root / relpath
    result: dict[str, Any] = {
        "document": relpath,
        "exists": path.exists(),
        "configured": {
            "summary_heading": policy.documents.progress_summary_heading,
            "records_heading": policy.documents.progress_records_heading,
        },
    }
    if not path.exists():
        result.update(
            {
                "supported": False,
                "hint": "文档不存在；可由用户创建，或显式执行 progress adopt-template",
            }
        )
        return result
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        result.update({"supported": False, "hint": "文档不是 UTF-8 文本，BioFlow 不会写入"})
        return result
    lines = text.splitlines()
    summary = _find_h1(lines, policy.documents.progress_summary_heading)
    records = _find_h1(lines, policy.documents.progress_records_heading)
    headings = [
        {"line": index + 1, "text": line.strip()}
        for index, line in enumerate(lines)
        if line.strip().startswith("#")
    ][:50]
    modules: list[dict[str, Any]] = []
    if records is not None:
        end = _section_end(lines, records)
        for index in range(records + 1, end):
            stripped = lines[index].strip()
            if stripped.startswith("## ") and not stripped.startswith("### "):
                modules.append({"line": index + 1, "name": stripped[3:].strip()})
    supported = summary is not None and records is not None and summary < records
    result.update(
        {
            "sha256": _sha256(text),
            "size": len(text),
            "supported": supported,
            "summary_found": summary is not None,
            "records_found": records is not None,
            "order_ok": summary < records if summary is not None and records is not None else False,
            "headings": headings,
            "module_blocks": modules,
            "hint": (
                "结构受支持，可先 progress preview 查看差异"
                if supported
                else "结构不受支持；请把真实模板的一级章节关键字写入 "
                "documents.progress_summary_heading / progress_records_heading，"
                "不要手工改 BioFlow 状态库"
            ),
        }
    )
    return result


def prepare_progress_update(session: Session, spec: ProgressUpdateSpec) -> dict[str, Any]:
    from .plans import prepare_plan

    preview = preview_progress(session, spec)
    plan_body = {
        "document": preview["document"],
        "module_id": preview["module_id"],
        "module": preview["module"],
        "expected_sha256": preview["sha256"],
        "new_content": preview["new_text"],
        "diff": preview["diff"],
        "changed": preview["changed"],
        "base_revision": preview["base_revision"],
        "module_block_found": preview["module_block_found"],
    }
    plan = prepare_plan(
        session,
        kind="progress",
        request={"module_id": spec.module_id, "summary_line": spec.summary_line,
                 "section_lines": spec.section_lines},
        plan=plan_body,
    )
    return {"plan": plan, "preview": {k: v for k, v in preview.items() if k != "new_text"}}


def _parameter_inputs(session: Session) -> tuple[Path, str, str]:
    docs = session.policy.documents
    name = docs.parameters
    if (Path(name).name != name or "\\" in name or not name.lower().endswith(".txt")
            or name in {docs.progress, docs.parameters_template, docs.progress_template}
            or session.is_protected(name)):
        raise SafetyError("正式参数目标必须是独立且非保护的根目录 TXT 文件")
    path = resolve_project_path(session.root, name, must_exist=True)
    template = resolve_project_path(session.root, docs.parameters_template, must_exist=True)
    if not template.name.lower().endswith(".txt") or not template.is_file() or not path.is_file():
        raise ValidationFailure("正式参数与模板须为 TXT 文件")
    try:
        text = path.read_bytes().decode("utf-8")
        example = template.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationFailure("正式参数文档或模板无法按 UTF-8 读取") from exc
    if not example.strip() or template.samefile(path):
        raise ValidationFailure("需要独立且非空的参数格式模板")
    return path, text, _sha256(example)


def preview_parameters(
    session: Session, module_id: str, section: str, *, prepare: bool = False,
) -> dict[str, Any]:
    """Replace only an unambiguous existing module body, preserving every other byte."""
    from .plans import prepare_plan

    revision = session.revision
    module = session.repo.module(module_id)
    path, text, template_digest = _parameter_inputs(session)
    lines = text.splitlines(keepends=True)
    headings = {f"## {module['name']}", f"## {module['relpath']}"}
    matches = [i for i, line in enumerate(lines) if line.strip().lstrip("\ufeff") in headings]
    if len(matches) != 1:
        raise ValidationFailure("无法唯一定位正式参数文档中的 ## 模块名，请检查项目模板")
    if not section.strip() or any(re.match(r"^#{1,2}(?:\s|$)", line.strip()) for line in section.splitlines()):
        raise ValidationFailure("请提供完整的模块参数正文，不要包含一级或二级标题")
    start = matches[0] + 1
    end = next((i for i in range(start, len(lines)) if re.match(r"^#{1,2}(?:\s|$)", lines[i].strip())),
               len(lines))
    newline = "\r\n" if lines[start - 1].endswith("\r\n") else "\n"
    prefix = "".join(lines[:start])
    if not prefix.endswith("\n"):
        prefix += newline
    updated = prefix + newline.join(section.rstrip("\r\n").splitlines()) + newline + "".join(lines[end:])
    diff = "".join(difflib.unified_diff(text.splitlines(True), updated.splitlines(True),
                                        fromfile=f"a/{path.name}", tofile=f"b/{path.name}"))
    result = {"module_id": module_id, "module": module["name"], "document": path.name, "diff": diff,
              "template": session.policy.documents.parameters_template, "changed": text != updated,
              "warnings": ["请核对模板字段、参数来源与历史变更，正文会替换该模块整个区段"]}
    if prepare and text != updated:
        result["plan"] = prepare_plan(
            session, kind="parameters", request={"module_id": module_id}, expected_revision=revision,
            plan={**result, "expected_sha256": _sha256(text), "template_sha256": template_digest,
                  "new_content": updated},
        )
    return result


def apply_document_plan(
    session: Session,
    repo: Repository,
    *,
    tx,
    plan: dict[str, Any],
) -> dict[str, Any]:
    body = plan["plan"]
    relpath = body["document"]
    kind = plan["kind"]
    if kind == "parameters":
        path, text, template_digest = _parameter_inputs(session)
        if (path.name != relpath or template_digest != body["template_sha256"]
                or session.policy.documents.parameters_template != body["template"]):
            raise ConflictError("参数文档配置或模板已变化，请重新预览")
    else:
        if relpath != session.policy.documents.progress:
            raise ConflictError("进度文档配置已变化，请重新预览")
        path = resolve_project_path(session.root, relpath, must_exist=True)
        text = path.read_text(encoding="utf-8")
    if _sha256(text) != body["expected_sha256"]:
        raise ConflictError(
            "正式文档在预览后被修改，拒绝覆盖",
            details={"path": relpath},
            recovery_hint="请重新预览并生成新的计划",
        )
    new_text = body["new_content"]
    if new_text == text:
        return {"written": False, "document": relpath, "note": "内容无变化"}
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(new_text.encode("utf-8"))
        tmp.chmod(path.stat().st_mode & 0o777)
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    repo.insert_document_export(
        {
            "kind": kind,
            "relpath": relpath,
            "source_revision": session.revision,
            "sha256": _sha256(new_text),
            "timestamp": now_iso(),
        }
    )
    session.event(
        tx,
        f"formal_{kind}_updated",
        target_type="module",
        target_id=body["module_id"],
        payload={"document": relpath, "sha256": _sha256(new_text)},
    )
    return {
        "written": True,
        "document": relpath,
        "module": body["module"],
        "sha256": _sha256(new_text),
    }


def builtin_progress_template() -> str:
    from importlib import resources

    return resources.files("bioflow.templates").joinpath(
        "Project_Progress_example.txt"
    ).read_text(encoding="utf-8")


def adopt_builtin_template(session: Session, *, dry_run: bool = False) -> dict[str, Any]:
    relpath = session.policy.documents.progress
    path = session.root / relpath
    if path.exists() and path.read_text(encoding="utf-8").strip():
        raise ConflictError(
            "正式进度文档已存在，不能采用内置模板覆盖",
            details={"path": relpath},
        )
    if dry_run:
        return {"dry_run": True, "path": relpath, "action": "would_create"}
    path.write_text(builtin_progress_template(), encoding="utf-8")
    with session.write() as tx:
        session.event(
            tx,
            "progress_template_adopted",
            payload={"document": relpath, "template": "builtin"},
        )
    return {"dry_run": False, "path": relpath, "adopted": True}


def guard_formal_document_write(relpath: str, policy) -> None:
    """Called by anything that intends to write a user-owned formal document."""
    if relpath not in {policy.documents.progress, policy.documents.parameters}:
        raise SafetyError("只允许通过专用命令写正式文档", details={"path": relpath})
