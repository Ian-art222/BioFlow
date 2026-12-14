"""Formal progress / parameter documents.

BioFlow never rewrites ``Project_Progress.txt`` implicitly, and it refuses to
guess a structure it cannot parse. Module headings default to level 2 and can be explicitly
configured at level 3 for nested templates:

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
from collections import Counter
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


def _heading(line: str) -> tuple[int, str]:
    match = re.fullmatch(r"(#{1,6})(?:[ \t]+(.*))?", line.removeprefix("\ufeff").strip())
    if not match:
        return (0, "")
    title = re.sub(r"[ \t]+#+$", "", match[2] or "")
    return len(match[1]), title.strip()


def _h1_matches(lines: list[str], keyword: str) -> list[int]:
    return [i for i, line in enumerate(lines)
            if _heading(line)[0] == 1 and keyword and keyword in _heading(line)[1]]


def _find_h1(lines: list[str], keyword: str) -> int | None:
    matches = _h1_matches(lines, keyword)
    if len(matches) > 1:
        raise ValidationFailure("一级标题匹配多次，无法唯一定位", details={"keyword": keyword})
    return matches[0] if matches else None


def _section_end(lines: list[str], start: int, level: int = 1) -> int:
    return next((i for i in range(start + 1, len(lines))
                 if 0 < _heading(lines[i])[0] <= level), len(lines))


def _newline(line: str) -> str:
    return "\r\n" if line.endswith("\r\n") else "\n"


def _target(session: Session, kind: str) -> Path:
    docs = session.policy.documents
    name = getattr(docs, kind)
    if (Path(name).name != name or "\\" in name or not name.lower().endswith(".txt")
            or docs.parameters == docs.progress or name in {docs.parameters_template, docs.progress_template}
            or session.is_protected(name)):
        raise SafetyError("正式文档必须是独立且非保护的根目录 TXT 文件")
    path = resolve_project_path(session.root, name)
    if path.exists() and not path.is_file():
        raise ValidationFailure("正式文档须为普通文件")
    return path


def load_document(session: Session, relpath: str) -> tuple[Path, str]:
    if relpath != session.policy.documents.progress:
        raise SafetyError("请使用项目配置的进度文档")
    path = _target(session, "progress")
    if not path.exists():
        raise NotFoundError(
            "正式文档不存在",
            details={"path": relpath},
            recovery_hint="请先按项目模板创建文档，或使用 --adopt-template 显式采用内置格式",
        )
    try:
        return path, path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationFailure("正式文档不是 UTF-8 文本", details={"path": relpath}) from exc


def _matches(lines: list[str], module: dict[str, Any], level: int) -> list[int]:
    titles = {(level, module["name"]), (level, module["relpath"])}
    return [i for i, line in enumerate(lines) if _heading(line) in titles]


def _body(text: str, level: int, newline: str) -> str:
    if not text.strip() or any(0 < _heading(line)[0] <= level for line in text.splitlines()):
        raise ValidationFailure("模块正文不能为空或包含同级及更高层级标题")
    return newline.join(text.rstrip("\r\n").splitlines()) + newline


def _edit_block(lines: list[str], heading: int, level: int, text: str, *,
                append: bool, keep_blank: bool = False) -> str:
    end = _section_end(lines, heading, level)
    start = heading + 1
    newline = _newline(lines[heading])
    if append:
        while end > start and not lines[end - 1].strip():
            end -= 1
        start = end
    elif keep_blank and start < end and not lines[start].strip():
        start += 1
    prefix = "".join(lines[:start])
    if not prefix.endswith("\n"):
        prefix += newline
    return prefix + _body(text, level, newline) + "".join(lines[end:])


def _update_summary(lines: list[str], start: int, end: int, module: dict[str, Any], value: str) -> None:
    newline = _newline(lines[start - 1])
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
            if not 2 <= len(fields) <= 12:
                raise ValidationFailure("速览表格应为 2 至 12 列")
            return fields

        rows = [cells(lines[i]) for i in indices]
        width = len(rows[0])
        if (len(rows) < 2 or rows[0][0] not in {"模块", "模块名称", "Module"}
                or len(set(rows[0])) != width or not all(rows[0])
                or any(len(r) != width for r in rows)
                or not all(re.fullmatch(r":?-{3,}:?", v) for v in rows[1])):
            raise ValidationFailure("无法识别进度速览表头或分隔行")
        replacement = cells(row)
        if len(replacement) != width:
            raise ValidationFailure("新行列数必须与速览表头一致")
        if replacement[0] not in names:
            raise ValidationFailure("新行首列必须对应指定模块")
        targets = [i for i, values in zip(indices[2:], rows[2:], strict=True) if values[0] in names]
        if len(targets) > 1:
            raise ValidationFailure("速览存在多条同名模块记录")
        if targets:
            lines[targets[0]] = row + newline
        else:
            lines.insert(indices[-1] + 1, row + newline)
        return

    if "|" in row:
        raise ValidationFailure("现有速览未使用表格，不允许混用表格和列表")
    targets = [i for i in indices if re.split(r"[：:]", lines[i].strip().lstrip("-* "), maxsplit=1)[0].strip() in names]
    if len(targets) > 1:
        raise ValidationFailure("速览存在多条同名模块记录")
    if targets:
        original = lines[targets[0]].lstrip()
        bullet = original[:2] if original.startswith(("- ", "* ")) else ""
        lines[targets[0]] = f"{bullet}{module['name']}：{row}{newline}"
    else:
        lines.insert(indices[-1] + 1 if indices else start, f"- {module['name']}：{row}{newline}")


def _build_new_text(
    text: str,
    module: dict[str, Any],
    summary_line: str | None,
    section_lines: list[str],
    *,
    summary_title: str,
    records_title: str,
    level: int = 2,
    append: bool = False,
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
    if summary_start >= records_start:
        raise ValidationFailure("正式进度文档章节顺序异常（速览应位于记录之前）")

    info: dict[str, Any] = {"body_updated": False, "section_created": False}
    summary_end = _section_end(lines, summary_start)
    if summary_line is not None:
        _update_summary(lines, summary_start + 1, summary_end, module, summary_line)

    # records section (recompute boundaries after possible insert)
    records_start = _find_h1(lines, records_title)
    assert records_start is not None
    records_end = _section_end(lines, records_start)
    matches = _matches(lines[records_start + 1:records_end], module, level)
    if len(matches) > 1:
        raise ValidationFailure("模块标题重复，无法唯一定位")
    info["section_created"] = not matches
    if not section_lines:
        return "".join(lines), info
    section = "\n".join(line.rstrip("\r\n") for line in section_lines)
    if matches:
        updated = _edit_block(
            lines, records_start + 1 + matches[0], level, section,
            append=append, keep_blank=True,
        )
        info["body_updated"] = updated != "".join(lines)
        return updated, info
    if level != 2 or append:
        raise ValidationFailure("缺少唯一的已有模块标题，无法确定追加位置或所属分类")
    newline = _newline(lines[records_start])
    insert_at = records_end
    while insert_at > records_start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    block = newline + "## " + module["name"] + newline * 2 + _body(section, level, newline)
    lines.insert(insert_at, block)
    info["body_updated"] = True
    return "".join(lines), info


def preview_progress(session: Session, spec: ProgressUpdateSpec) -> dict[str, Any]:
    repo = session.repo
    revision = session.revision
    module = repo.module(spec.module_id)
    if spec.append and not spec.section_lines:
        raise ValidationFailure("追加记录时请提供正文")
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
        level=policy.documents.progress_module_level,
        append=spec.append,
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
        name for level, name in map(_heading, text.splitlines())
        if level == policy.documents.progress_module_level
    ]
    return {
        "document": policy.documents.progress,
        "module_id": module["id"],
        "module": module["name"],
        "diff": diff,
        "changed": new_text != text,
        "sha256": _sha256(text),
        "size": len(text),
        "base_revision": revision,
        "module_block_found": not info["section_created"],
        "body_updated": info["body_updated"],
        "module_sections": other_modules,
        "warnings": warnings,
        "new_text": new_text,
    }


# Numbered plain text is an inspection-only format. Numeric matches do not
# authorize edits: a renamed directory can refer to a different scientific task.
_CHAPTER = re.compile(r"[一二三四五六七八九十百]+、\s*(.+)")
_MODULE = re.compile(r"(?:Module\s+|模块\s*)([0-9]{1,6})\s*[:：]\s*(\S.*)", re.I)
_SECTION = re.compile(r"[0-9]{1,6}[.、]\s*(\S.*)")
_FOLDER = re.compile(r"([0-9]{1,6})[.、]\s*\S.*")


def _numbered_progress(lines, docs):
    chapters = {
        i: m[1]
        for i, line in enumerate(lines)
        if (m := _CHAPTER.fullmatch(line.removeprefix("\ufeff").rstrip()))
    }
    sections = [i for i, title in chapters.items() if title == docs.progress_records_heading]
    summaries = [i for i, title in chapters.items() if title == docs.progress_summary_heading]
    if not sections and not summaries:
        return None
    ordered = len(sections) == len(summaries) == 1 and summaries[0] < sections[0]
    blocks = []
    if ordered:
        start = sections[0]
        end = next((i for i in chapters if i > start), len(lines))
        for i in range(start + 1, end):
            match = _MODULE.fullmatch(lines[i].rstrip())
            if match:
                blocks.append({"line": i + 1, "number": int(match[1]), "name": match[2]})
    counts = Counter(b["number"] for b in blocks)
    duplicate = [str(n) for n, count in counts.items() if count > 1]
    supported = ordered and bool(blocks) and not duplicate
    return {
        "format": "numbered",
        "editable": False,
        "supported": supported,
        "summary_found": len(summaries) == 1,
        "records_found": len(sections) == 1,
        "ambiguous_headings": len(sections) > 1 or len(summaries) > 1,
        "duplicate_modules": duplicate,
        "module_blocks": blocks,
        "order_ok": ordered,
        "headings": [{"line": i + 1, "text": lines[i].strip()} for i in chapters][:50],
        "hint": "编号文本仅支持只读检查" if supported else "请核对编号、重复模块及章节顺序",
    }


def _numbered_parameters(lines, modules):
    numbered = {}
    named = {}
    for i, line in enumerate(lines, 1):
        heading = _SECTION.fullmatch(line.removeprefix("\ufeff").rstrip())
        if not heading:
            continue
        match = _MODULE.fullmatch(heading[1])
        if match:
            numbered.setdefault(int(match[1]), []).append(i)
        elif title := re.match(r"([^:：]+)[:：]", heading[1]):
            named.setdefault(title[1].strip(), []).append(i)
    if not numbered and not named:
        return None
    numbers = [int(m[1]) if (m := _FOLDER.fullmatch(mod["relpath"])) else None for mod in modules]
    counts = Counter(numbers)
    result = []
    for module, number in zip(modules, numbers, strict=True):
        hits = numbered.get(number, []) if number is not None else named.get(module["relpath"], [])
        duplicate = len(hits) > 1 or (number is not None and counts[number] > 1)
        result.append(
            {
                "module": module["name"],
                "lines": hits,
                "basis": "number" if number is not None else "name",
                "status": "duplicate" if duplicate else "unique" if hits else "missing",
            }
        )
    return result


def inspect_progress(session: Session) -> dict[str, Any]:
    """Read-only structure report: helps adapt a real template without guessing."""
    policy = session.policy
    relpath = policy.documents.progress
    path = _target(session, "progress")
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
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        result.update({"supported": False, "hint": "文档不是 UTF-8 文本，BioFlow 不会写入"})
        return result
    lines = text.splitlines()
    if not any(_heading(line)[0] for line in lines):
        numbered = _numbered_progress(lines, policy.documents)
        if numbered is not None:
            return {**result, **numbered, "sha256": _sha256(text), "size": len(text)}
    summaries = _h1_matches(lines, policy.documents.progress_summary_heading)
    sections = _h1_matches(lines, policy.documents.progress_records_heading)
    summary = summaries[0] if len(summaries) == 1 else None
    records = sections[0] if len(sections) == 1 else None
    level = policy.documents.progress_module_level
    result["configured"]["module_level"] = level
    result["ambiguous_headings"] = len(summaries) > 1 or len(sections) > 1
    headings = [
        {"line": index + 1, "text": line.strip()}
        for index, line in enumerate(lines)
        if _heading(line)[0]
    ][:50]
    modules: list[dict[str, Any]] = []
    if records is not None:
        end = _section_end(lines, records)
        for index in range(records + 1, end):
            depth, name = _heading(lines[index])
            if depth == level:
                modules.append({"line": index + 1, "name": name})
    names = Counter(m["name"] for m in modules)
    duplicates = sorted(name for name, count in names.items() if count > 1)
    result["duplicate_modules"] = duplicates
    supported = summary is not None and records is not None and summary < records and not duplicates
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
        "module_level": session.policy.documents.progress_module_level,
        "summary_heading": session.policy.documents.progress_summary_heading,
        "records_heading": session.policy.documents.progress_records_heading,
        "module_id": preview["module_id"],
        "module": preview["module"],
        "expected_sha256": preview["sha256"],
        "new_content": preview["new_text"],
        "diff": preview["diff"],
        "changed": preview["changed"],
        "base_revision": preview["base_revision"],
        "module_block_found": preview["module_block_found"],
        "body_updated": preview["body_updated"],
    }
    plan = prepare_plan(
        session,
        kind="progress",
        request={"module_id": spec.module_id, "summary_line": spec.summary_line,
                 "section_lines": spec.section_lines, "append": spec.append},
        expected_revision=preview["base_revision"],
        plan=plan_body,
    )
    return {"plan": plan, "preview": {k: v for k, v in preview.items() if k != "new_text"}}


def _parameter_inputs(session: Session) -> tuple[Path, str, str]:
    docs = session.policy.documents
    path = _target(session, "parameters")
    if not path.exists():
        raise NotFoundError("正式参数文档不存在")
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


def inspect_parameters(session: Session) -> dict[str, Any]:
    """Report module coverage and template readiness without returning document bodies."""
    docs = session.policy.documents
    level = docs.parameters_module_level
    path = _target(session, "parameters")
    report = {
        "document": docs.parameters,
        "exists": path.exists(),
        "template": docs.parameters_template,
        "module_level": level,
        "template_ready": False,
        "supported": False,
        "modules": [],
    }
    if not path.exists():
        return {**report, "hint": "正式参数文档不存在"}
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return {**report, "hint": "正式参数文档不是 UTF-8 文本"}
    lines = text.splitlines()
    report["sha256"] = _sha256(text)
    modules = session.repo.modules()
    numbered = None
    if not any(_heading(line)[0] for line in lines):
        numbered = _numbered_parameters(lines, modules)
    if numbered is not None:
        report.update(format="numbered", editable=False, modules=numbered)
    for module in modules if numbered is None else []:
        positions = [i + 1 for i in _matches(lines, module, level)]
        status = "unique" if len(positions) == 1 else "duplicate" if positions else "missing"
        report["modules"].append({"module": module["name"], "lines": positions, "status": status})
    try:
        _, _, report["template_sha256"] = _parameter_inputs(session)
    except (NotFoundError, ValidationFailure) as exc:
        return {**report, "hint": str(exc)}
    report["template_ready"] = True
    report["supported"] = any(m["status"] == "unique" for m in report["modules"])
    if numbered is not None:
        report["hint"] = "编号文本仅支持只读检查，编号匹配的记录需核对标题与目录"
    else:
        report["hint"] = "仅可编辑唯一命中的模块，模板字段和历史仍需人工核对"
    return report


def preview_parameters(
    session: Session, module_id: str, section: str, *, prepare: bool = False, append: bool = False,
) -> dict[str, Any]:
    """Replace only an unambiguous existing module body, preserving every other byte."""
    from .plans import prepare_plan

    revision = session.revision
    module = session.repo.module(module_id)
    path, text, template_digest = _parameter_inputs(session)
    lines = text.splitlines(keepends=True)
    level = session.policy.documents.parameters_module_level
    matches = _matches(lines, module, level)
    if len(matches) != 1:
        raise ValidationFailure("无法唯一定位参数文档中的模块标题，请核对层级与名称")
    updated = _edit_block(lines, matches[0], level, section, append=append)
    diff = "".join(difflib.unified_diff(text.splitlines(True), updated.splitlines(True),
                                        fromfile=f"a/{path.name}", tofile=f"b/{path.name}"))
    result = {"module_id": module_id, "module": module["name"], "document": path.name, "diff": diff,
              "template": session.policy.documents.parameters_template, "changed": text != updated,
              "module_level": level, "append": append,
              "warnings": ["仅追加到模块末尾，请核对参数来源与变更日期" if append else "请核对模板字段、参数来源与历史变更，正文会替换该模块整个区段"]}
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
    docs = session.policy.documents
    if body.get("module_level", 2) != getattr(docs, kind + "_module_level"):
        raise ConflictError("模块标题层级已变化，请重新预览")
    if kind == "parameters":
        path, text, template_digest = _parameter_inputs(session)
        if (path.name != relpath or template_digest != body["template_sha256"]
                or session.policy.documents.parameters_template != body["template"]):
            raise ConflictError("参数文档配置或模板已变化，请重新预览")
    else:
        if (relpath != docs.progress
            or body.get("summary_heading", docs.progress_summary_heading) != docs.progress_summary_heading
            or body.get("records_heading", docs.progress_records_heading) != docs.progress_records_heading):
            raise ConflictError("进度文档配置已变化，请重新预览")
        path, text = load_document(session, relpath)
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
        payload={"document": relpath, "sha256": _sha256(new_text),
                 "body_updated": body.get("body_updated", False)},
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
    path = _target(session, "progress")
    if path.exists() and path.read_bytes().decode("utf-8").strip():
        raise ConflictError(
            "正式进度文档已存在，不能采用内置模板覆盖",
            details={"path": relpath},
        )
    if dry_run:
        return {"dry_run": True, "path": relpath, "action": "would_create"}
    with session.write() as tx:
        path.write_text(builtin_progress_template(), encoding="utf-8")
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
