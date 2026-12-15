from __future__ import annotations

import json

import pytest

from bioflow.core.errors import ConflictError
from bioflow.core.models import ArtifactSpec, CheckpointSpec, ParameterEventSpec, RunSpec
from bioflow.runtime import Session
from bioflow.services import artifacts as artifacts_service
from bioflow.services import branches as branches_service
from bioflow.services import checkpoints as checkpoints_service
from bioflow.services import modules as modules_service
from bioflow.services import nodes as nodes_service
from bioflow.services import parameters as parameters_service
from bioflow.services import plans as plans_service
from bioflow.services import progress as progress_service
from bioflow.services import project as project_service
from tests.conftest import make_node, write_file


# --------------------------------------------------------------------------- #
# modules
# --------------------------------------------------------------------------- #
def test_module_register_with_name_and_profile(session: Session) -> None:
    (session.root / "3.富集分析").mkdir()
    result = modules_service.register_module(
        session, path="3.富集分析", name="富集", profile="scRNA-seq"
    )
    assert result["module"]["name"] == "富集"
    again = modules_service.register_module(session, path="3.富集分析")
    assert again["already_registered"] is True
    assert len(modules_service.list_modules(session)) == 3


def test_module_prepare_dry_run(session: Session) -> None:
    module = session.repo.module_by_relpath("1.数据质控")
    result = modules_service.prepare_module(session, module_id=module["id"], dry_run=True)
    assert all(a["action"] == "create" for a in result["actions"])
    assert not (session.root / "1.数据质控/1.Script").exists()
    # second run reports existing
    modules_service.prepare_module(session, module_id=module["id"])
    result = modules_service.prepare_module(session, module_id=module["id"])
    assert all(a["action"] == "exists" for a in result["actions"])


def test_resolve_module_by_name_and_id(session: Session) -> None:
    module = session.repo.module_by_relpath("1.数据质控")
    assert modules_service.resolve_module(session, module["id"])["id"] == module["id"]
    assert modules_service.resolve_module(session, "1.数据质控")["id"] == module["id"]


# --------------------------------------------------------------------------- #
# artifacts
# --------------------------------------------------------------------------- #
def test_register_artifact_standalone(session: Session, qc_chain: dict) -> None:
    write_file(session.root, "2.细胞聚类/2.Figure/umap.pdf", "pdf")
    artifact = artifacts_service.register_artifact(
        session, ArtifactSpec(relpath="2.细胞聚类/2.Figure/umap.pdf", kind="figure")
    )
    assert artifact["storage_status"] == "present"
    assert artifact["size_bytes"] == 3
    listed = artifacts_service.artifact_entries(session)
    assert any(a["relpath"].endswith("umap.pdf") for a in listed)


def test_register_artifact_missing_file_is_recorded_as_missing(session: Session) -> None:
    artifact = artifacts_service.register_artifact(
        session, ArtifactSpec(relpath="2.细胞聚类/4.Result/never.rds")
    )
    assert artifact["storage_status"] == "missing"
    entries = artifacts_service.artifact_entries(session)
    entry = next(e for e in entries if e["id"] == artifact["id"])
    assert entry["exists"] is False


def test_protected_kind_rules(session: Session) -> None:
    from bioflow.core.errors import SafetyError

    with pytest.raises(SafetyError):
        artifacts_service.register_artifact(
            session,
            ArtifactSpec(relpath="Database/RawData/raw_counts.mtx", kind="output"),
        )
    artifact = artifacts_service.register_artifact(
        session,
        ArtifactSpec(relpath="Database/RawData/raw_counts.mtx", kind="input"),
    )
    assert artifact["protected"] is True
    assert artifact["ownership"] == "external"


def test_valid_only_filters_rejected_runs(session: Session, live_chain: dict) -> None:
    from bioflow.services import plans as plans_service

    entries = artifacts_service.artifact_entries(
        session, run_id=live_chain["deg"], valid_only=True
    )
    assert entries
    preview = nodes_service.preview_invalidation(session, live_chain["qc"], "错误")
    plan = plans_service.prepare_plan(
        session, kind="invalidate", request={"run_id": live_chain["qc"]}, plan=preview
    )
    plans_service.apply_plan(session, plan["id"], digest=plan["digest"])
    assert artifacts_service.artifact_entries(session, run_id=live_chain["deg"], valid_only=True) == []


def test_artifact_entries_by_branch(session: Session, qc_chain: dict) -> None:
    branch = branches_service.create_branch(
        session, name="cluster", tips=[qc_chain["cluster"]]
    )["branch"]
    entries = artifacts_service.artifact_entries(session, branch_id=branch["id"])
    assert {e["relpath"] for e in entries} >= {
        "2.细胞聚类/4.Result/cluster_v1.rds",
        "2.细胞聚类/4.Result/harmony_v1.rds",
    }


def test_refresh_artifact_status(session: Session, qc_chain: dict) -> None:
    artifact = next(
        a
        for a in session.repo.artifacts()
        if a["relpath"] == "2.细胞聚类/4.Result/deg_v1.csv"
    )
    (session.root / artifact["relpath"]).unlink()
    refreshed = artifacts_service.refresh_artifact_status(session, artifact["id"])
    assert refreshed["storage_status"] == "missing"


# --------------------------------------------------------------------------- #
# nodes extras
# --------------------------------------------------------------------------- #
def test_graph_view_scopes(session: Session, qc_chain: dict) -> None:
    module = session.repo.module_by_relpath("2.细胞聚类")
    view = nodes_service.graph_view(session, module_id=module["id"])
    assert len(view["nodes"]) == 4
    assert {e["child"] for e in view["edges"]} >= {qc_chain["cluster"]}
    assert "digraph bioflow" in nodes_service.to_dot(view)

    focused = nodes_service.graph_view(session, run_id=qc_chain["cluster"], depth=1)
    assert {n["run_id"] for n in focused["nodes"]} == {qc_chain["cluster"], qc_chain["harmony"]}

    branch = branches_service.create_branch(
        session, name="deg", tips=[qc_chain["deg"]]
    )["branch"]
    by_branch = nodes_service.graph_view(session, branch_id=branch["id"])
    assert len(by_branch["nodes"]) == 4
    assert by_branch["roots"] == [qc_chain["qc"]]


def test_shared_flag_marks_multi_consumer(session: Session, qc_chain: dict) -> None:
    view = nodes_service.graph_view(session, module_id=None)
    shared = set(view["shared_runs"])
    assert qc_chain["cluster"] in shared
    assert qc_chain["qc"] not in shared


def test_set_validation_and_protection(session: Session, qc_chain: dict) -> None:
    run = nodes_service.set_validation_status(session, qc_chain["deg"], "passed")
    assert run["validation_status"] == "passed"
    from bioflow.core.errors import UsageError

    with pytest.raises(UsageError):
        nodes_service.set_validation_status(session, qc_chain["deg"], "maybe")

    artifact = session.repo.refs_of_run(qc_chain["deg"])[0]
    protected = nodes_service.mark_artifact_protected(session, artifact["id"], True)
    assert protected["protected"] is True
    from bioflow.core.errors import SafetyError

    with pytest.raises(SafetyError):
        nodes_service.mark_artifact_protected(session, artifact["id"], False)


def test_list_runs_and_nodes(session: Session, qc_chain: dict) -> None:
    rows = nodes_service.list_runs(session, module_id=session.repo.module_by_relpath("1.数据质控")["id"])
    assert len(rows) == 1
    invalid = nodes_service.list_runs(session, validity="invalidated")
    assert invalid == []
    nodes = nodes_service.list_nodes(session)
    assert len(nodes) == 5
    assert {n["logical_name"] for n in nodes} >= {"QC", "Cluster"}


def test_inspect_reports_warning_for_incomplete(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    result = nodes_service.register_run(
        session,
        node,
        RunSpec(method="x", inputs=[{"relpath": "1.数据质控/4.Result/missing.rds"}]),
    )
    detail = nodes_service.inspect_run(session, result["run"]["id"])
    assert any("依赖关系不完整" in w for w in detail["warnings"])


# --------------------------------------------------------------------------- #
# parameters
# --------------------------------------------------------------------------- #
def test_parameter_list_and_record(session: Session, qc_chain: dict) -> None:
    module = session.repo.module_by_relpath("2.细胞聚类")
    data = parameters_service.list_parameters(session, module_id=module["id"])
    assert data["runs"]
    harmony = parameters_service.list_parameters(session, run_id=qc_chain["harmony"])
    assert harmony["runs"][0]["parameters"] == {"theta": 2}

    event = parameters_service.record_parameter_event(
        session,
        ParameterEventSpec(
            module_id=module["id"],
            run_id=qc_chain["harmony"],
            key="theta",
            old_value=2,
            new_value=3,
            confirmed=False,
        ),
    )
    assert event["confirmed"] is False
    listed = parameters_service.list_parameters(session, run_id=qc_chain["harmony"])
    assert listed["events"][0]["key"] == "theta"


def test_parameter_change_audited_on_finish(session: Session) -> None:
    from bioflow.core.models import FinishSpec

    node = make_node(session, "1.数据质控", "QC")
    run = nodes_service.register_run(
        session, node, RunSpec(method="x", parameters={"min_cells": 3})
    )["run"]["id"]
    nodes_service.finish_run(
        session, run, FinishSpec(execution_status="succeeded", parameters={"min_cells": 10})
    )
    events = session.repo.parameter_events(run_id=run)
    assert events and events[0]["key"] == "min_cells"
    assert session.repo.run(run)["params"] == {"min_cells": 10}


# --------------------------------------------------------------------------- #
# checkpoints
# --------------------------------------------------------------------------- #
def test_checkpoint_by_id_and_session_key(session: Session, qc_chain: dict) -> None:
    first = checkpoints_service.save_checkpoint(
        session, CheckpointSpec(session_key="s1", task="第一步", run_ids=[qc_chain["qc"]])
    )
    second = checkpoints_service.save_checkpoint(
        session, CheckpointSpec(session_key="s1", task="第二步")
    )
    assert second["supersedes_id"] == first["id"]
    by_id = checkpoints_service.show_checkpoint(session, checkpoint_id=first["id"])
    assert by_id["task"]["task"] == "第一步"
    latest = checkpoints_service.show_checkpoint(session, session_key="s1")
    assert latest["task"]["task"] == "第二步"
    assert checkpoints_service.show_checkpoint(session, session_key="nope") is None


# --------------------------------------------------------------------------- #
# plans metadata
# --------------------------------------------------------------------------- #
def test_plan_file_roundtrip(session: Session, qc_chain: dict) -> None:
    preview = nodes_service.preview_invalidation(session, qc_chain["deg"], "错误")
    plan = plans_service.prepare_plan(
        session, kind="invalidate", request={"run_id": qc_chain["deg"]}, plan=preview
    )
    path = plans_service.plan_file_path(session, plan["id"])
    data = plans_service.read_plan_file(path)
    assert data["digest"] == plan["digest"]
    assert plans_service.list_plans(session)[0]["id"] == plan["id"]
    body = plans_service.canonical_body(
        plan["kind"], plan["base_revision"], plan["request"], plan["plan"]
    )
    assert plan["digest"] == __import__("hashlib").sha256(body.encode()).hexdigest()


def test_plan_file_tamper_detected(session: Session, qc_chain: dict) -> None:
    from bioflow.core.errors import SafetyError

    preview = nodes_service.preview_invalidation(session, qc_chain["deg"], "错误")
    plan = plans_service.prepare_plan(
        session, kind="invalidate", request={"run_id": qc_chain["deg"]}, plan=preview
    )
    path = plans_service.plan_file_path(session, plan["id"])
    data = json.loads(path.read_text(encoding="utf-8"))
    data["plan"]["reason"] = "被篡改"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SafetyError):
        plans_service.read_plan_file(path)


def test_approve_requires_prepared_plan(session: Session, qc_chain: dict) -> None:
    preview = nodes_service.preview_invalidation(session, qc_chain["deg"], "错误")
    plan = plans_service.prepare_plan(
        session, kind="invalidate", request={"run_id": qc_chain["deg"]}, plan=preview
    )
    plans_service.apply_plan(session, plan["id"], digest=plan["digest"])
    with pytest.raises(ConflictError):
        plans_service.approve_plan(session, plan["id"])


def test_expired_plan_refused(session: Session, qc_chain: dict) -> None:
    from bioflow.core.errors import ConflictError as CE

    preview = nodes_service.preview_invalidation(session, qc_chain["deg"], "错误")
    plan = plans_service.prepare_plan(
        session,
        kind="invalidate",
        request={"run_id": qc_chain["deg"]},
        plan=preview,
        ttl_hours=-1,
    )
    with pytest.raises(CE):
        plans_service.apply_plan(session, plan["id"], digest=plan["digest"])


# --------------------------------------------------------------------------- #
# project / progress helpers
# --------------------------------------------------------------------------- #
def test_status_for_single_module(session: Session, qc_chain: dict) -> None:
    module = session.repo.module_by_relpath("1.数据质控")
    status = project_service.project_status(session, module_id=module["id"])
    assert len(status["modules"]) == 1
    assert status["modules"][0]["runs"] == 1


def test_status_with_formal_documents(session: Session, qc_chain: dict) -> None:
    write_file(
        session.root,
        "Project_Progress.txt",
        "# 进度模块速览\n\n- 1.数据质控：完成\n\n# 模块分析记录\n\n## 1.数据质控\n\n- 记录\n",
    )
    write_file(session.root, "Project_Parameters.txt", "# 参数\n")
    status = project_service.project_status(session)
    assert status["documents"]["progress"]["exists"] is True
    assert status["documents"]["parameters"]["exists"] is True


def test_progress_summary_insert_and_section_create(session: Session, qc_chain: dict) -> None:
    from bioflow.core.models import ProgressUpdateSpec

    write_file(
        session.root,
        "Project_Progress.txt",
        "# 进度模块速览\n\n# 模块分析记录\n\n",
    )
    module = session.repo.module_by_relpath("2.细胞聚类")
    preview = progress_service.preview_progress(
        session,
        ProgressUpdateSpec(
            module_id=module["id"], summary_line="新模块", section_lines=["- 第一条记录"]
        ),
    )
    assert preview["module_block_found"] is False
    prepared = progress_service.prepare_progress_update(
        session,
        ProgressUpdateSpec(
            module_id=module["id"], summary_line="新模块", section_lines=["- 第一条记录"]
        ),
    )
    plans_service.apply_plan(
        session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
    )
    text = (session.root / "Project_Progress.txt").read_text(encoding="utf-8")
    assert "- 2.细胞聚类：新模块" in text
    assert "## 2.细胞聚类" in text
    assert "- 第一条记录" in text


def test_progress_no_change_reports_warning(session: Session, qc_chain: dict) -> None:
    from bioflow.core.models import ProgressUpdateSpec

    write_file(
        session.root,
        "Project_Progress.txt",
        "# 进度模块速览\n\n- 1.数据质控：完成\n\n# 模块分析记录\n\n## 1.数据质控\n\n- 记录\n",
    )
    module = session.repo.module_by_relpath("1.数据质控")
    preview = progress_service.preview_progress(
        session, ProgressUpdateSpec(module_id=module["id"], section_lines=["- 记录"])
    )
    assert preview["changed"] is False
    assert any("没有变化" in w for w in preview["warnings"])


def test_progress_guard_blocks_other_documents(session: Session) -> None:
    from bioflow.core.errors import SafetyError

    with pytest.raises(SafetyError):
        progress_service.guard_formal_document_write("random.txt", session.policy)


def test_schema_info() -> None:
    from bioflow import SCHEMA_VERSION

    info = project_service.schema_info()
    assert info["schema_version"] == SCHEMA_VERSION
