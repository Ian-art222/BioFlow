import pytest

from bioflow.core.errors import ConflictError, ValidationFailure
from bioflow.services import plans, progress
from tests.conftest import write_file


def test_parameter_document_scoped_plan(project_root, session):
    source = "# 参数\n## 1.数据质控\n版本 A\n## 2.细胞聚类\n保留\n"
    doc = write_file(project_root, "Project_Parameters.txt", source)
    example = write_file(project_root, "Database/Project_Parameters_example.txt", "# 参数\n## 示例\n示例值\n")
    mid = session.repo.module_by_name("1.数据质控")["id"]
    revision = session.revision
    change = "版本 B\n日期未单独记录，版本 A 改为 B"
    preview = progress.preview_parameters(session, mid, change)
    assert "+版本 B" in preview["diff"] and "示例值" not in preview["diff"]
    assert session.revision == revision
    plan = progress.preview_parameters(session, mid, change, prepare=True)["plan"]
    assert doc.read_text() == source
    example.write_text("changed")
    with pytest.raises(ConflictError):
        plans.apply_plan(session, plan["id"], digest=plan["digest"])
    plan = progress.preview_parameters(session, mid, change, prepare=True)["plan"]
    doc.write_text(source + "新记录")
    with pytest.raises(ConflictError):
        plans.apply_plan(session, plan["id"], digest=plan["digest"])
    doc.write_text(source)
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    assert doc.read_text() == source.replace("版本 A", change)
    assert session.repo.latest_document_export("parameters", doc.name)
    with pytest.raises(ValidationFailure):
        progress.preview_parameters(session, mid, "意外\n## 其他模块")
    doc.write_text(source + "## 1.数据质控\n重复")
    with pytest.raises(ValidationFailure):
        progress.preview_parameters(session, mid, change)
