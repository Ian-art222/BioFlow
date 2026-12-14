import hashlib
import json

import pytest

from bioflow.core.errors import ConflictError, ValidationFailure
from bioflow.core.models import ProgressUpdateSpec
from bioflow.services import plans, progress
from tests.conftest import write_file

NAME = "1.数据质控"
PARAMS = "Project_Parameters.txt"
PROGRESS = "Project_Progress.txt"
TEMPLATE = "Database/Project_Parameters_example.txt"
BODY = "## 分类\r\n### 1.数据质控\r\n已有记录\r\n\r\n## 其他分类\r\n保留原文"
HEADER = "\ufeff# 进度模块速览\r\n- 1.数据质控：原始\r\n# 模块分析记录\r\n"


def test_inspect_parameters_reports_conflicts_without_body(session, cli_env):
    rev = session.revision

    def inspect():
        result = cli_env("--json", "params", "inspect")
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)["data"]

    assert not inspect()["exists"]
    path = write_file(session.root, PARAMS, "## 1.数据质控\n保密内容\n")
    report = inspect()
    assert report["exists"] and not report["template_ready"] and not report["supported"]
    write_file(session.root, TEMPLATE, "# 独立模板\n")
    report = inspect()
    assert report["supported"] and report["modules"][0]["lines"] == [1]
    assert report["modules"][1]["status"] == "missing"
    assert "保密内容" not in str(report)
    path.write_text(path.read_text() + "## 1.数据质控\n")
    report = inspect()
    assert not report["supported"] and report["modules"][0]["status"] == "duplicate"
    assert session.revision == rev


@pytest.mark.parametrize("kind", ["progress", "parameters"])
def test_nested_modules_append_and_preserve_bytes(session, kind):
    mid = session.repo.module_by_relpath(NAME)["id"]
    docs = session.policy.documents
    setattr(docs, kind + "_module_level", 3)
    text = (HEADER if kind == "progress" else "\ufeff# 参数\r\n") + BODY
    path = write_file(session.root, getattr(docs, kind), text)
    write_file(session.root, TEMPLATE, "# 模板")
    if kind == "progress":
        report = progress.inspect_progress(session)
        assert report["module_blocks"] == [{"line": 5, "name": NAME}]
        prepared = progress.prepare_progress_update(
            session, ProgressUpdateSpec(module_id=mid, append=True, section_lines=["新记录"])
        )
    else:
        assert progress.inspect_parameters(session)["modules"][0]["lines"] == [3]
        prepared = progress.preview_parameters(session, mid, "新记录", append=True, prepare=True)
    plan = prepared["plan"]
    assert path.read_bytes() == text.encode()
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    expected = text.replace("已有记录\r\n", "已有记录\r\n新记录\r\n")
    assert path.read_bytes() == expected.encode()


def test_progress_rejects_ambiguous_headings_and_newline_drift(session):
    mid = session.repo.module_by_relpath(NAME)["id"]
    path = write_file(session.root, PROGRESS, HEADER + "## 1.数据质控\r\n旧\r\n")
    spec = ProgressUpdateSpec(module_id=mid, summary_line="完成")
    preview = progress.preview_progress(session, spec)
    assert preview["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert preview["new_text"].encode() == path.read_bytes().replace(
        "原始".encode(), "完成".encode()
    )
    plan = progress.prepare_progress_update(session, spec)["plan"]
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
    with pytest.raises(ConflictError):
        plans.apply_plan(session, plan["id"], digest=plan["digest"])
    path.write_text(HEADER + "# 模块分析记录\n")
    assert not progress.inspect_progress(session)["supported"]
    with pytest.raises(ValidationFailure):
        progress.preview_progress(session, spec)


def test_nested_append_does_not_guess_scope(session):
    mid = session.repo.module_by_relpath(NAME)["id"]
    session.policy.documents.progress_module_level = 3
    path = write_file(session.root, PROGRESS, HEADER + BODY)
    for content in [HEADER, HEADER + BODY + "\n### 1.数据质控\n"]:
        path.write_text(content)
        with pytest.raises(ValidationFailure):
            progress.preview_progress(
                session, ProgressUpdateSpec(module_id=mid, append=True, section_lines=["new"])
            )
    path.write_text(HEADER + BODY)
    with pytest.raises(ValidationFailure):
        progress.preview_progress(
            session, ProgressUpdateSpec(module_id=mid, section_lines=["### 其他模块"])
        )


def test_append_cli_and_configuration_drift(session, cli_env):
    path = write_file(session.root, PROGRESS, HEADER + "## 1.数据质控\r\n旧记录")
    result = cli_env(
        "--json", "progress", "preview", "--module", NAME, "--line", "增量", "--append", "--prepare"
    )
    assert result.exit_code == 0, result.output
    plan = json.loads(result.stdout)["data"]["plan"]
    assert plan["plan"]["new_content"].endswith("旧记录\r\n增量\r\n")
    session.policy.documents.progress_module_level = 3
    with pytest.raises(ConflictError):
        plans.apply_plan(session, plan["id"], digest=plan["digest"])
    assert path.read_bytes().endswith("旧记录".encode())


def test_document_mcp_inspection_and_append_only_preview(session):
    from bioflow.mcp import tools

    mid = session.repo.module_by_name(NAME)["id"]
    p = write_file(session.root, PROGRESS, HEADER + "## 1.数据质控\r\n旧记录\r\n")
    q = write_file(session.root, PARAMS, "# 参数\n## 1.数据质控\n旧参数\n")
    write_file(session.root, TEMPLATE, "# 模板")
    before = (p.read_bytes(), q.read_bytes(), session.revision)
    reports = tools.inspect_documents(session.root)["data"]
    assert reports["progress"]["supported"] and reports["parameters"]["supported"]
    a = tools.preview_progress(session.root, mid, section_lines=["新记录"], append=True)
    b = tools.preview_parameters(session.root, mid, "新参数", append=True)
    assert "+新记录" in a["data"]["diff"] and "-旧记录" not in a["data"]["diff"]
    assert "+新参数" in b["data"]["diff"] and "-旧参数" not in b["data"]["diff"]
    assert "new_text" not in a["data"] and "plan" not in b["data"]
    assert (p.read_bytes(), q.read_bytes(), session.revision) == before
    assert not session.repo.plans()
