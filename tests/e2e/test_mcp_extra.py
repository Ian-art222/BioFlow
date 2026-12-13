"""MCP tool coverage: every tool, permission guards and error semantics."""

from __future__ import annotations

from pathlib import Path

from bioflow.mcp import tools as mcp_tools
from bioflow.services import branches as branches_service
from bioflow.services import nodes as nodes_service
from bioflow.services import plans as plans_service
from tests.conftest import write_file


def test_read_only_tools(project_root: Path, session, qc_chain: dict) -> None:
    policy = mcp_tools.get_project_policy(project_root)
    assert policy["ok"] and policy["data"]["policy"]["directories"]["protected"] == ["Database"]

    graph = mcp_tools.get_analysis_graph(project_root)
    assert graph["ok"] and len(graph["data"]["nodes"]) == 5

    focused = mcp_tools.get_analysis_graph(project_root, run_id=qc_chain["cluster"], depth=1)
    assert focused["ok"] and len(focused["data"]["nodes"]) == 2

    detail = mcp_tools.inspect_node(project_root, qc_chain["cluster"])
    assert detail["ok"] and detail["data"]["node"]["logical_name"] == "Cluster"

    listed = mcp_tools.list_artifacts(project_root, run_id=qc_chain["deg"])
    assert listed["ok"] and listed["data"]["artifacts"]

    report = mcp_tools.validate_outputs(project_root, module_id=None, run_id=qc_chain["qc"])
    assert report["ok"] and report["data"]["checks"]

    preview = mcp_tools.preview_invalidation(project_root, qc_chain["qc"], "方法错误")
    assert preview["ok"] and len(preview["data"]["affected_runs"]) == 5

    branches_service.create_branch(session, name="anno", tips=[qc_chain["annotation"]])
    branches_service.create_branch(session, name="deg", tips=[qc_chain["deg"]])
    prune = mcp_tools.preview_prune(project_root, ["deg"])
    assert prune["ok"] and prune["data"]["executable"] is True


def test_unknown_ids_return_structured_errors(project_root: Path, session) -> None:
    assert mcp_tools.inspect_node(project_root, "nope")["error"]["code"] == "not_found"
    assert mcp_tools.preview_prune(project_root, ["nope"])["error"]["code"] == "not_found"
    assert mcp_tools.preview_progress(project_root, "nope")["error"]["code"] == "not_found"


def test_preview_progress_diff(project_root: Path, session) -> None:
    write_file(
        session.root,
        "Project_Progress.txt",
        "# 进度模块速览\n\n# 模块分析记录\n\n",
    )
    module_id = session.repo.module_by_relpath("1.数据质控")["id"]
    result = mcp_tools.preview_progress(
        project_root, module_id, summary_line="完成", section_lines=["- 记录"]
    )
    assert result["ok"] and "完成" in result["data"]["diff"]
    assert "new_text" not in result["data"]


def test_registration_tools(project_root: Path, session) -> None:
    node = nodes_service.create_node(
        session, module_id=session.repo.module_by_relpath("1.数据质控")["id"], logical_name="MCPQC"
    )["node"]["id"]
    registered = mcp_tools.register_analysis(
        project_root, node, {"method": "Seurat", "parameters": {"min_cells": 3}}
    )
    assert registered["ok"]
    run_id = registered["data"]["run"]["id"]
    assert registered["data"]["run"]["version"] == 1

    write_file(session.root, "1.数据质控/4.Result/mcp.rds")
    finished = mcp_tools.finish_analysis(
        project_root,
        run_id,
        {"execution_status": "succeeded", "exit_code": 0,
         "outputs": [{"relpath": "1.数据质控/4.Result/mcp.rds"}]},
    )
    assert finished["ok"] and finished["data"]["run"]["validity"] == "valid"

    artifact = mcp_tools.register_artifact(
        project_root, {"relpath": "1.数据质控/4.Result/mcp.rds", "kind": "output"}, run_id
    )
    assert artifact["ok"] and artifact["data"]["producing_run_id"] == run_id

    checkpoint = mcp_tools.save_checkpoint(
        project_root, {"session_key": "mcp", "task": "登记测试", "run_ids": [run_id]}
    )
    assert checkpoint["ok"] and checkpoint["data"]["task"]["task"] == "登记测试"


def test_invalid_specs_are_reported(project_root: Path, session) -> None:
    node = nodes_service.create_node(
        session, module_id=session.repo.module_by_relpath("1.数据质控")["id"], logical_name="Spec"
    )["node"]["id"]
    bad = mcp_tools.register_analysis(project_root, node, {"method": "x", "unknown": 1})
    assert bad["ok"] is False and bad["error"]["code"] == "validation_failed"


def test_readonly_mode_blocks_writes(project_root: Path, session, monkeypatch) -> None:
    monkeypatch.setattr(mcp_tools, "WRITES_ENABLED", False)
    node = nodes_service.create_node(
        session, module_id=session.repo.module_by_relpath("1.数据质控")["id"], logical_name="RO"
    )["node"]["id"]
    result = mcp_tools.register_analysis(project_root, node, {"method": "x"})
    assert result["ok"] is False and result["error"]["code"] == "writes_disabled"
    checkpoint = mcp_tools.save_checkpoint(project_root, {"task": "x"})
    assert checkpoint["error"]["code"] == "writes_disabled"


def test_readonly_mode_blocks_controlled_changes(
    project_root: Path, session, qc_chain: dict, monkeypatch
) -> None:
    from bioflow.services import plans as plans_service

    branches_service.create_branch(session, name="ro-branch", tips=[qc_chain["cluster"]])
    prepared = branches_service.prepare_accept(session, "ro-branch")
    token = plans_service.approve_plan(session, prepared["plan"]["id"])
    monkeypatch.setattr(mcp_tools, "WRITES_ENABLED", False)
    result = mcp_tools.accept_branch(project_root, token["token"])
    assert result["ok"] is False
    assert result["error"]["code"] == "writes_disabled"


def test_wrong_token_scope(project_root: Path, session, qc_chain: dict) -> None:
    branches_service.create_branch(session, name="cluster", tips=[qc_chain["cluster"]])
    prepared = branches_service.prepare_accept(session, "cluster")
    token = plans_service.approve_plan(session, prepared["plan"]["id"])
    assert mcp_tools.invalidate_node(project_root, token["token"])["error"]["code"] == "scope_mismatch"
    assert mcp_tools.prune_branch(project_root, token["token"])["error"]["code"] == "scope_mismatch"
