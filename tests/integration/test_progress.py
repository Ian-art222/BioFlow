from __future__ import annotations

import hashlib

import pytest

from bioflow.core.errors import ConflictError, ValidationFailure
from bioflow.core.models import ProgressUpdateSpec
from bioflow.runtime import Session
from bioflow.services import plans as plans_service
from bioflow.services import progress as progress_service
from tests.conftest import write_file

DOC = """# 进度模块速览

- 1.数据质控：QC 完成
- 2.细胞聚类：进行中

# 模块分析记录

## 1.数据质控

- 2026-01-01：完成 QC，保留 8123 个细胞

## 2.细胞聚类

- 2026-01-02：开始 Harmony
"""


@pytest.fixture
def doc(session: Session):
    return write_file(session.root, "Project_Progress.txt", DOC)


def test_preview_does_not_write(session: Session, doc, qc_chain: dict) -> None:
    module = session.repo.module_by_relpath("1.数据质控")
    before = hashlib.sha256(doc.read_bytes()).hexdigest()
    preview = progress_service.preview_progress(
        session,
        ProgressUpdateSpec(
            module_id=module["id"],
            summary_line="QC 方法已更新",
            section_lines=["- 2026-02-01：QC_v2 重新执行", "- 参数：min_cells=5"],
        ),
    )
    assert preview["changed"] is True
    assert "- 2026-01-01：完成 QC" in preview["diff"]
    assert hashlib.sha256(doc.read_bytes()).hexdigest() == before


def test_custom_section_titles_are_configurable(session: Session, qc_chain: dict) -> None:
    custom = """# 一、进度总览

- 1.数据质控：QC 完成

# 二、模块记录

## 1.数据质控

- 2026-01-01：完成 QC
"""
    write_file(session.root, "Project_Progress.txt", custom)
    session.bundle.base.documents.progress_summary_heading = "进度总览"
    session.bundle.base.documents.progress_records_heading = "模块记录"
    module = session.repo.module_by_relpath("1.数据质控")
    preview = progress_service.preview_progress(
        session,
        ProgressUpdateSpec(module_id=module["id"], section_lines=["- 2026-02-01：新记录"]),
    )
    assert preview["changed"] is True
    assert "- 2026-02-01：新记录" in preview["new_text"]
    assert preview["module_block_found"] is True


def test_inspect_reports_supported_structure(session: Session, doc, qc_chain: dict) -> None:
    report = progress_service.inspect_progress(session)
    assert report["supported"] is True
    assert report["summary_found"] and report["records_found"]
    assert {m["name"] for m in report["module_blocks"]} == {"1.数据质控", "2.细胞聚类"}


def test_inspect_reports_unsupported_structure(session: Session) -> None:
    write_file(session.root, "Project_Progress.txt", "# 别的标题\n\n## 1.数据质控\n- x\n")
    report = progress_service.inspect_progress(session)
    assert report["supported"] is False
    assert report["headings"]
    assert "progress_summary_heading" in report["hint"]


def test_apply_updates_only_target_module(session: Session, doc, qc_chain: dict) -> None:
    module = session.repo.module_by_relpath("1.数据质控")
    prepared = progress_service.prepare_progress_update(
        session,
        ProgressUpdateSpec(
            module_id=module["id"],
            summary_line="QC 方法已更新",
            section_lines=["- 2026-02-01：QC_v2 重新执行"],
        ),
    )
    plan = prepared["plan"]
    result = plans_service.apply_plan(session, plan["id"], digest=plan["digest"])
    assert result["written"] is True
    text = doc.read_text(encoding="utf-8")
    assert "- 1.数据质控：QC 方法已更新" in text
    assert "- 2026-02-01：QC_v2 重新执行" in text
    assert "- 2026-01-01：完成 QC" not in text  # module block replaced
    # other module untouched
    assert "- 2026-01-02：开始 Harmony" in text
    assert "- 2.细胞聚类：进行中" in text


def test_external_edit_refused(session: Session, doc, qc_chain: dict) -> None:
    module = session.repo.module_by_relpath("1.数据质控")
    prepared = progress_service.prepare_progress_update(
        session,
        ProgressUpdateSpec(module_id=module["id"], section_lines=["- 新记录"]),
    )
    doc.write_text(DOC + "\n- 用户手工追加\n", encoding="utf-8")
    with pytest.raises(ConflictError):
        plans_service.apply_plan(
            session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
        )


def test_unparsable_document_stops(session: Session, qc_chain: dict) -> None:
    write_file(session.root, "Project_Progress.txt", "# 随便写的\n\n没有标准章节\n")
    module = session.repo.module_by_relpath("1.数据质控")
    with pytest.raises(ValidationFailure):
        progress_service.preview_progress(
            session, ProgressUpdateSpec(module_id=module["id"], section_lines=["- x"])
        )


def test_missing_document_requires_explicit_adoption(session: Session) -> None:
    from bioflow.core.errors import NotFoundError

    module = session.repo.module_by_relpath("1.数据质控")
    with pytest.raises(NotFoundError):
        progress_service.preview_progress(
            session, ProgressUpdateSpec(module_id=module["id"], section_lines=["- x"])
        )
    result = progress_service.adopt_builtin_template(session)
    assert result["adopted"] is True
    assert (session.root / "Project_Progress.txt").exists()
    with pytest.raises(ConflictError):
        progress_service.adopt_builtin_template(session)


def test_table_summary_refused(session: Session, qc_chain: dict) -> None:
    write_file(
        session.root,
        "Project_Progress.txt",
        "# 进度模块速览\n\n| 模块 | 状态 |\n|---|---|\n| 1.数据质控 | 完成 |\n\n"
        "# 模块分析记录\n\n## 1.数据质控\n\n- 记录\n",
    )
    module = session.repo.module_by_relpath("1.数据质控")
    with pytest.raises(ValidationFailure):
        progress_service.preview_progress(
            session,
            ProgressUpdateSpec(module_id=module["id"], summary_line="新状态"),
        )


def test_summary_only_keeps_history(session, doc):
    mid = session.repo.module_by_relpath("1.数据质控")["id"]
    result = progress_service.preview_progress(session, ProgressUpdateSpec(module_id=mid, summary_line="已确认"))
    assert result["new_text"] == DOC.replace("QC 完成", "已确认")


def test_update_exact_five_column_row(session, doc):
    mid = session.repo.module_by_relpath("1.数据质控")["id"]
    old = "| 1.数据质控 | QC | 完成 | 未记录 | 初步 |"
    header = "| 模块 | 分析内容 | 状态 | 最近更新 | 主要结果 |\n|---|---|---|---|---|"
    text = DOC.replace("- 1.数据质控：QC 完成\n- 2.细胞聚类：进行中",
                       header + "\n| 11.数据质控 | QC | 待核实 | 未记录 | 无 |\n" + old)
    doc.write_text(text)
    new = old.replace("初步", "已确认")
    result = progress_service.preview_progress(session, ProgressUpdateSpec(module_id=mid, summary_line=new))
    assert result["new_text"] == text.replace(old, new)
    for line in [new.replace("1.", "2."), new + " extra", new + "\n# x", "只给状态"]:
        with pytest.raises(ValidationFailure):
            progress_service.preview_progress(session, ProgressUpdateSpec(module_id=mid, summary_line=line))
