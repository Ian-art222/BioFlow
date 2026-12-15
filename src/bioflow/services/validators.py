"""Structured validation of registered outputs.

Structural checks (paths, existence, naming, fingerprints) always run. ``deep``
checks add syntax parsing and file-format inspection with optional libraries:

* ``ast`` for Python, ``Rscript parse()`` for R, ``bash -n`` for shell
* Pillow for TIFF/PNG/JPEG resolution
* PyMuPDF for PDF font sizes (text layer only)
* openpyxl for XLSX fonts, freeze panes and auto-filter

Anything that cannot be established programmatically (legend semantics, whether
a title is a *good* SCI title, aesthetics) is reported as ``manual`` - never as
``pass``. Missing optional libraries degrade to ``manual`` with an install hint.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import PurePosixPath
from typing import Any

from ..runtime import Session
from .artifacts import artifact_availability

SCRIPT_NAME = re.compile(r"^\d+\.[Ss]cript-[\w\u4e00-\u9fff\-\.]+\.(R|r|py|sh)$")
FIGURE_DIR = re.compile(r"^(Figure S?\d+)\. .+")
MAX_PARSE_BYTES = 5 * 1024 * 1024
MAX_XLSX_BYTES = 20 * 1024 * 1024
MAX_PDF_BYTES = 200 * 1024 * 1024
PDF_PAGE_LIMIT = 30
XLSX_CELL_LIMIT = 5000


def _check(
    check_id: str, target: str, status: str, message: str, evidence: dict | None = None
) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "target": target,
        "status": status,
        "message": message,
        "evidence": evidence or {},
    }


def validate_outputs(
    session: Session,
    *,
    module_id: str | None = None,
    run_id: str | None = None,
    deep: bool = False,
) -> dict[str, Any]:
    repo = session.repo
    policy = session.policy
    checks: list[dict[str, Any]] = []
    deep = deep or policy.validators.check_tiff_dpi

    integrity = session.db.integrity_check()
    checks.append(
        _check(
            "db_integrity",
            ".bioflow/state.sqlite",
            "pass" if not integrity else "fail",
            "数据库完整性检查通过" if not integrity else "数据库完整性检查失败",
            {"problems": integrity},
        )
    )

    runs = [repo.run(run_id)] if run_id else repo.runs()
    if module_id and not run_id:
        node_module = {n["id"]: n["module_id"] for n in repo.nodes()}
        runs = [r for r in runs if node_module.get(r["node_id"]) == module_id]

    if run_id:
        artifacts_to_check = repo.refs_of_run(run_id)
    elif module_id:
        module_run_ids = {r["id"] for r in runs}
        artifacts_to_check = [
            a for a in repo.artifacts() if a["producing_run_id"] in module_run_ids
        ]
    else:
        artifacts_to_check = repo.artifacts()

    run_by_id = {r["id"]: r for r in runs}
    for run in runs:
        if run["validity"] != "valid":
            continue
        if not run["input_complete"]:
            checks.append(
                _check(
                    "dependency_completeness",
                    run["id"],
                    "warning",
                    "该运行依赖登记不完整，追溯范围可能不足",
                )
            )

    checked_artifacts: set[str] = set()
    checked_bundles: set[PurePosixPath] = set()
    for artifact in artifacts_to_check:
        if artifact["id"] in checked_artifacts:
            continue
        checked_artifacts.add(artifact["id"])
        producer = run_by_id.get(artifact.get("producing_run_id") or "")
        relpath = artifact["relpath"]
        pure = PurePosixPath(relpath)
        path = session.root / relpath
        suffix = pure.suffix.lower().lstrip(".")
        if not path.exists():
            checks.append(
                _check(
                    "artifact_exists",
                    relpath,
                    "fail",
                    "登记为 present 的文件不存在",
                    {"artifact_id": artifact["id"]},
                )
            )
            continue
        if artifact["fingerprint"] and artifact_availability(session.root, artifact)[1] is not None:
            checks.append(
                _check(
                    "artifact_fingerprint",
                    relpath,
                    "warning",
                    "文件指纹与登记不一致（可能被外部改写）"
                    + ("" if producer is None else f"；生成运行 {producer['id'][:8]}"),
                    {"artifact_id": artifact["id"]},
                )
            )
        figure = FIGURE_DIR.fullmatch(pure.parent.name)
        in_figure = pure.parent.parent.name == policy.directories.figure
        figure_script = bool(figure and in_figure and pure.name == pure.parent.name + ".R")
        if artifact["kind"] == "script":
            if not figure_script and not SCRIPT_NAME.fullmatch(pure.name):
                checks.append(
                    _check(
                        "script_naming",
                        relpath,
                        "warning" if policy.validators.strict_naming else "manual",
                        "脚本名建议为“编号.Script-主要作用.扩展名”",
                    )
                )
            else:
                checks.append(_check("script_naming", relpath, "pass", "脚本命名符合规范"))
            if deep and suffix in {"py", "r", "sh"}:
                checks.append(_check_script_syntax(session, relpath, path, suffix))
        if artifact["kind"] == "figure":
            if not figure or not in_figure or pure.stem != pure.parent.name:
                checks.append(_check("figure_naming", relpath, "warning", "图件应与 Figure X. 名称 目录同名"))
            elif pure.parent not in checked_bundles:
                checked_bundles.add(pure.parent)
                names = [f"{pure.stem}.{ext}" for ext in ["R", *policy.figure.formats]]
                if policy.figure.bilingual_legend:
                    names.append(f"{figure[1]}. Legend.txt")
                missing = [name for name in names if not (path.parent / name).is_file()]
                checks.append(_check(
                    "figure_bundle", str(pure.parent), "warning" if missing else "pass",
                    "缺少配套文件" if missing else "图件配套文件齐全", {"missing": missing},
                ))
            if suffix not in {f.lower() for f in policy.figure.formats}:
                checks.append(
                    _check(
                        "figure_format",
                        relpath,
                        "fail",
                        f"图表格式 {suffix} 不在允许列表 {policy.figure.formats}",
                    )
                )
            else:
                checks.append(_check("figure_format", relpath, "pass", "图表格式符合配置"))
            if deep:
                checks.extend(_check_figure_quality(session, relpath, path, suffix))
            else:
                checks.append(
                    _check(
                        "figure_dpi",
                        relpath,
                        "manual",
                        f"需人工确认 {policy.figure.dpi} DPI 与最小字号 {policy.figure.min_font_pt} pt",
                    )
                )
            checks.append(
                _check("figure_legend", relpath, "manual", "需人工确认中英文图注完整且无冗余标题")
            )
        if artifact["kind"] == "table":
            if suffix != policy.table.format.lower():
                checks.append(
                    _check(
                        "table_format",
                        relpath,
                        "fail",
                        f"表格格式应为 {policy.table.format}",
                    )
                )
            if deep and suffix == "xlsx":
                checks.extend(_check_xlsx_style(session, relpath, path))
            else:
                checks.append(
                    _check(
                        "table_style",
                        relpath,
                        "manual",
                        f"需人工确认 {policy.table.font} {policy.table.font_pt} pt、英文表题、无冻结窗格与自动筛选",
                    )
                )
            checks.append(
                _check("table_title", relpath, "manual", "需人工确认第一行为英文 SCI 表题")
            )
        # Discovery records generic output references. A matching figure bundle
        # location does not declare an imported file to be a formal figure.
        bundle_output = (
            figure
            and in_figure
            and (
                (
                    pure.stem == pure.parent.name
                    and suffix in {f.lower() for f in policy.figure.formats}
                )
                or pure.name in {f"{figure[1]}. Legend.txt", f"{pure.parent.name}.Legend.txt"}
            )
        )
        expected_dir = {
            "script": policy.directories.figure if figure_script else policy.directories.script,
            "figure": policy.directories.figure,
            "table": policy.directories.table,
            "output": policy.directories.figure if bundle_output else policy.directories.result,
        }.get(artifact["kind"])
        if expected_dir and expected_dir not in pure.parts:
            checks.append(
                _check(
                    "artifact_location",
                    relpath,
                    "fail" if policy.validators.strict_naming else "warning",
                    f"{artifact['kind']} 应按规范放在 {expected_dir}/ 下",
                )
            )

    for document in (policy.documents.progress, policy.documents.parameters):
        path = session.root / document
        checks.append(
            _check(
                "formal_document",
                document,
                "pass" if path.exists() else "warning",
                "正式文档存在" if path.exists() else "正式文档缺失（不自动创建）",
            )
        )

    summary = {
        status: sum(1 for c in checks if c["status"] == status)
        for status in ("pass", "fail", "warning", "manual", "not_applicable")
    }
    return {
        "checks": checks,
        "summary": summary,
        "note": "manual 项必须由人工确认，不能视为已经通过",
    }


# --------------------------------------------------------------------------- #
# Deep checks (optional dependencies degrade to manual)
# --------------------------------------------------------------------------- #
def _check_script_syntax(
    session: Session, relpath: str, path, suffix: str
) -> dict[str, Any]:
    try:
        size = path.stat().st_size
    except OSError as exc:
        return _check("script_syntax", relpath, "fail", f"无法读取脚本: {exc}")
    if size > MAX_PARSE_BYTES:
        return _check(
            "script_syntax",
            relpath,
            "manual",
            f"脚本 {size} 字节超过语法检查上限，跳过（避免读取大型文件）",
        )
    if suffix == "py":
        import ast

        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            ast.parse(source, filename=relpath)
        except SyntaxError as exc:
            return _check(
                "script_syntax",
                relpath,
                "fail",
                f"Python 语法错误: 第 {exc.lineno} 行 {exc.msg}",
                {"lineno": exc.lineno, "offset": exc.offset},
            )
        except OSError as exc:
            return _check("script_syntax", relpath, "fail", f"无法读取脚本: {exc}")
        return _check("script_syntax", relpath, "pass", "Python 语法检查通过（未执行代码）")
    if suffix == "r":
        rscript = shutil.which("Rscript")
        if not rscript:
            return _check(
                "script_syntax",
                relpath,
                "manual",
                "未找到 Rscript，无法做 R 语法检查（只解析、不执行）",
            )
        env = {"BIOFLOW_R_FILE": str(path), "PATH": "/usr/bin:/bin:/usr/local/bin"}
        try:
            proc = subprocess.run(
                [
                    rscript,
                    "--vanilla",
                    "-e",
                    "invisible(parse(file=Sys.getenv('BIOFLOW_R_FILE')))",
                ],
                capture_output=True,
                # R can truncate a diagnostic inside a multibyte path.
                encoding="utf-8",
                errors="replace",
                timeout=20,
                cwd=session.root,
                env=env,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return _check("script_syntax", relpath, "manual", f"R 语法检查未完成: {exc}")
        if proc.returncode != 0:
            return _check(
                "script_syntax",
                relpath,
                "fail",
                "R 语法错误（parse 失败，未执行脚本）",
                {"stderr": proc.stderr[-1000:]},
            )
        return _check("script_syntax", relpath, "pass", "R 语法检查通过（仅 parse，未执行）")
    bash = shutil.which("bash")
    if not bash:
        return _check("script_syntax", relpath, "manual", "未找到 bash，跳过 shell 语法检查")
    try:
        proc = subprocess.run(
            [bash, "-n", str(path)],
            capture_output=True,
            text=True,
            timeout=20,
            cwd=session.root,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _check("script_syntax", relpath, "manual", f"shell 语法检查未完成: {exc}")
    if proc.returncode != 0:
        return _check(
            "script_syntax",
            relpath,
            "fail",
            "shell 语法错误（bash -n，仅解析）",
            {"stderr": proc.stderr[-1000:]},
        )
    return _check("script_syntax", relpath, "pass", "shell 语法检查通过（bash -n，未执行）")


def _dpi_from_tiff(image) -> tuple[float | None, float | None]:
    try:
        tags = image.tag_v2
        unit = int(tags.get(296, 2))
        x = tags.get(282)
        y = tags.get(283)
        if x is None or y is None:
            return None, None
        factor = 2.54 if unit == 3 else 1.0
        return float(x) * factor, float(y) * factor
    except Exception:  # noqa: BLE001 - malformed metadata is reported, not raised
        return None, None


def _check_figure_quality(
    session: Session, relpath: str, path, suffix: str
) -> list[dict[str, Any]]:
    policy = session.policy
    checks: list[dict[str, Any]] = []
    if suffix in {"tif", "tiff", "png", "jpg", "jpeg"}:
        try:
            from PIL import Image
        except ImportError:
            return [
                _check(
                    "figure_dpi",
                    relpath,
                    "manual",
                    "未安装 Pillow，无法读取图像 DPI（pip install 'bioflow[validation]'）",
                )
            ]
        try:
            with Image.open(path) as image:
                if suffix in {"tif", "tiff"}:
                    dpi_x, dpi_y = _dpi_from_tiff(image)
                else:
                    dpi = image.info.get("dpi")
                    dpi_x, dpi_y = (float(dpi[0]), float(dpi[1])) if dpi else (None, None)
                width, height = image.size
        except Exception as exc:  # noqa: BLE001
            return [_check("figure_dpi", relpath, "fail", f"无法读取图像元数据: {exc}")]
        if dpi_x is None or dpi_y is None:
            checks.append(
                _check(
                    "figure_dpi",
                    relpath,
                    "warning",
                    "图像未写入 DPI 元数据，需人工确认",
                    {"size": [width, height]},
                )
            )
        else:
            low = min(dpi_x, dpi_y)
            checks.append(
                _check(
                    "figure_dpi",
                    relpath,
                    "fail" if low + 0.5 < policy.figure.dpi else "pass",
                    f"实测 {dpi_x:.0f}×{dpi_y:.0f} DPI，要求 {policy.figure.dpi} DPI",
                    {"dpi_x": round(dpi_x, 2), "dpi_y": round(dpi_y, 2),
                     "size": [width, height]},
                )
            )
        return checks
    if suffix == "pdf":
        try:
            import pymupdf
        except ImportError:
            try:
                import fitz as pymupdf  # type: ignore[no-redef]
            except ImportError:
                return [
                    _check(
                        "figure_dpi",
                        relpath,
                        "manual",
                        "未安装 PyMuPDF，无法检查 PDF 字号（pip install 'bioflow[validation]'）",
                    )
                ]
        try:
            if path.stat().st_size > MAX_PDF_BYTES:
                return [
                    _check("figure_dpi", relpath, "manual", "PDF 超过 200 MB，跳过深度检查")
                ]
            document = pymupdf.open(path)
        except Exception as exc:  # noqa: BLE001
            return [_check("figure_dpi", relpath, "fail", f"无法打开 PDF: {exc}")]
        try:
            pages = min(len(document), PDF_PAGE_LIMIT)
            sizes: list[float] = []
            fonts: set[str] = set()
            for page_no in range(pages):
                data = document[page_no].get_text("dict")
                for block in data.get("blocks", []):
                    for line in block.get("lines", []):
                        for span in line.get("spans", []):
                            if span.get("text", "").strip():
                                sizes.append(float(span.get("size", 0)))
                                fonts.add(str(span.get("font", "")))
        finally:
            document.close()
        if not sizes:
            checks.append(
                _check(
                    "figure_dpi",
                    relpath,
                    "manual",
                    "PDF 没有可提取的文本层（可能是扫描图或已转曲），需人工确认字号",
                )
            )
        else:
            low = min(sizes)
            checks.append(
                _check(
                    "figure_dpi",
                    relpath,
                    "fail" if low + 0.1 < policy.figure.min_font_pt else "pass",
                    f"文本最小字号 {low:.1f} pt，要求 ≥ {policy.figure.min_font_pt} pt"
                    f"（检查前 {pages} 页）",
                    {"min_pt": round(low, 2), "pages_checked": pages, "fonts": sorted(fonts)},
                )
            )
            has_target = any(policy.figure.font.lower() in f.lower() for f in fonts)
            checks.append(
                _check(
                    "figure_font",
                    relpath,
                    "pass" if has_target else "warning",
                    f"字体列表{'包含' if has_target else '未发现'} {policy.figure.font}；"
                    "子集化/替换字体需人工复核",
                    {"fonts": sorted(fonts)},
                )
            )
        return checks
    return []


def _check_xlsx_style(session: Session, relpath: str, path) -> list[dict[str, Any]]:
    policy = session.policy
    try:
        from openpyxl import load_workbook
    except ImportError:
        return [
            _check(
                "table_style",
                relpath,
                "manual",
                "未安装 openpyxl，无法检查 XLSX 样式（pip install 'bioflow[validation]'）",
            )
        ]
    try:
        if path.stat().st_size > MAX_XLSX_BYTES:
            return [_check("table_style", relpath, "manual", "XLSX 超过 20 MB，跳过深度检查")]
        workbook = load_workbook(path, read_only=False, data_only=True)
    except Exception as exc:  # noqa: BLE001
        return [_check("table_style", relpath, "fail", f"无法打开 XLSX: {exc}")]
    fonts: dict[tuple[str, float], int] = {}
    freeze = []
    autofilter = []
    inspected = 0
    try:
        for sheet in workbook.worksheets:
            if sheet.freeze_panes:
                freeze.append({"sheet": sheet.title, "freeze_panes": sheet.freeze_panes})
            if sheet.auto_filter.ref:
                autofilter.append({"sheet": sheet.title, "ref": sheet.auto_filter.ref})
            for row in sheet.iter_rows():
                for cell in row:
                    if inspected >= XLSX_CELL_LIMIT:
                        break
                    inspected += 1
                    font = cell.font
                    name = font.name or "(default)"
                    size = float(font.sz or 0)
                    fonts[(name, size)] = fonts.get((name, size), 0) + 1
                if inspected >= XLSX_CELL_LIMIT:
                    break
    finally:
        workbook.close()
    wrong = [
        {"font": name, "size": size, "cells": count}
        for (name, size), count in fonts.items()
        if name != policy.table.font or abs(size - policy.table.font_pt) > 0.1
    ]
    checks = [
        _check(
            "table_font",
            relpath,
            "fail" if wrong else "pass",
            (
                f"发现 {len(wrong)} 种字体/字号不符合 {policy.table.font} "
                f"{policy.table.font_pt} pt"
            )
            if wrong
            else f"字体与字号符合 {policy.table.font} {policy.table.font_pt} pt",
            {"fonts": [{"font": k[0], "size": k[1], "cells": v} for k, v in fonts.items()],
             "cells_checked": inspected},
        ),
        _check(
            "table_freeze_panes",
            relpath,
            "fail" if freeze else "pass",
            "存在冻结窗格" if freeze else "无冻结窗格",
            {"sheets": freeze},
        ),
        _check(
            "table_auto_filter",
            relpath,
            "fail" if autofilter else "pass",
            "存在自动筛选" if autofilter else "无自动筛选",
            {"sheets": autofilter},
        ),
    ]
    return checks
