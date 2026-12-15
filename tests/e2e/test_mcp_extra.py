"""MCP tool coverage: every tool, permission guards and error semantics."""

from __future__ import annotations

from pathlib import Path

import pytest

from bioflow.core.models import ArtifactSpec, CheckpointSpec, FinishSpec, RunSpec
from bioflow.mcp import tools as mcp_tools
from bioflow.services import artifacts, checkpoints
from bioflow.services import branches as branches_service
from bioflow.services import nodes as nodes_service
from bioflow.services import plans as plans_service
from tests.conftest import write_file


def test_read_only_tools(project_root: Path, session, live_chain: dict) -> None:
    policy = mcp_tools.get_project_policy(project_root)
    assert policy["ok"] and policy["data"]["policy"]["directories"]["protected"] == ["Database"]

    graph = mcp_tools.get_analysis_graph(project_root)
    assert graph["ok"] and len(graph["data"]["nodes"]) == 5

    focused = mcp_tools.get_analysis_graph(project_root, run_id=live_chain["cluster"], depth=1)
    assert focused["ok"] and len(focused["data"]["nodes"]) == 2

    detail = mcp_tools.inspect_node(project_root, live_chain["cluster"])
    assert detail["ok"] and detail["data"]["node"]["logical_name"] == "Cluster"

    listed = mcp_tools.list_artifacts(project_root, run_id=live_chain["deg"])
    assert listed["ok"] and listed["data"]["artifacts"]

    report = mcp_tools.validate_outputs(project_root, module_id=None, run_id=live_chain["qc"])
    assert report["ok"] and report["data"]["checks"]

    preview = mcp_tools.preview_invalidation(project_root, live_chain["qc"], "方法错误")
    assert preview["ok"] and len(preview["data"]["affected_runs"]) == 5

    branches_service.create_branch(session, name="anno", tips=[live_chain["annotation"]])
    branches_service.create_branch(session, name="deg", tips=[live_chain["deg"]])
    prune = mcp_tools.preview_prune(project_root, ["deg"])
    assert prune["ok"] and prune["data"]["executable"] is True


def test_mcp_keeps_unverified_history_out_of_default_list(project_root, qc_chain):
    rid = qc_chain["deg"]
    assert not mcp_tools.list_artifacts(project_root, run_id=rid)["data"]["artifacts"]
    rows = mcp_tools.list_artifacts(project_root, run_id=rid, valid_only=False)["data"]["artifacts"]
    assert rows and not any(row["reusable"] for row in rows)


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
    spec = {"method": "Seurat", "parameters": {"min_cells": 3}}
    assert not mcp_tools.register_analysis(project_root, node, spec)["ok"]
    registered = nodes_service.register_run(session, node, RunSpec(**spec))
    run_id = registered["run"]["id"]
    assert registered["run"]["version"] == 1
    path = "1.数据质控/4.Result/mcp.rds"
    write_file(session.root, path)
    finish = {"execution_status":"succeeded","exit_code":0,"outputs":[{"relpath":path}]}
    assert not mcp_tools.finish_analysis(project_root, run_id, finish)["ok"]
    finished = nodes_service.finish_run(session, run_id, FinishSpec(**finish))
    assert finished["run"]["validity"] == "valid"
    assert not mcp_tools.register_artifact(project_root, {"relpath":path}, run_id)["ok"]
    artifact = artifacts.register_artifact(session, ArtifactSpec(relpath=path, producing_run_id=run_id))
    assert artifact["producing_run_id"] == run_id
    spec = {"session_key":"mcp","task":"登记测试","run_ids":[run_id]}
    assert not mcp_tools.save_checkpoint(project_root, spec)["ok"]
    assert checkpoints.save_checkpoint(session, CheckpointSpec(**spec))["task"]["task"] == "登记测试"


def test_invalid_specs_are_reported(project_root: Path, session) -> None:
    node = nodes_service.create_node(
        session, module_id=session.repo.module_by_relpath("1.数据质控")["id"], logical_name="Spec"
    )["node"]["id"]
    bad = mcp_tools.register_analysis(project_root, node, {"method": "x", "unknown": 1})
    assert bad["ok"] is False and bad["error"]["code"] == "approval_required"
    with pytest.raises(ValueError):
        RunSpec.model_validate({"method":"x","unknown":1})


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
    project_root: Path, session, live_chain: dict, monkeypatch
) -> None:
    from bioflow.services import plans as plans_service

    branches_service.create_branch(session, name="ro-branch", tips=[live_chain["cluster"]])
    prepared = branches_service.prepare_accept(session, "ro-branch")
    token = plans_service.approve_plan(session, prepared["plan"]["id"])
    monkeypatch.setattr(mcp_tools, "WRITES_ENABLED", False)
    result = mcp_tools.accept_branch(project_root, token["token"])
    assert result["ok"] is False
    assert result["error"]["code"] == "writes_disabled"


def test_wrong_token_scope(project_root: Path, session, live_chain: dict) -> None:
    branches_service.create_branch(session, name="cluster", tips=[live_chain["cluster"]])
    prepared = branches_service.prepare_accept(session, "cluster")
    token = plans_service.approve_plan(session, prepared["plan"]["id"])
    assert mcp_tools.invalidate_node(project_root, token["token"])["error"]["code"] == "scope_mismatch"
    assert mcp_tools.prune_branch(project_root, token["token"])["error"]["code"] == "scope_mismatch"


def test_reads_and_disabled_writes_never_migrate_legacy(project_root, cli_env, monkeypatch):
    import sqlite3
    from contextlib import closing

    from bioflow.mcp import server

    db = project_root / ".bioflow/state.sqlite"
    with closing(sqlite3.connect(db)) as con:
        con.executescript("PRAGMA user_version=3; UPDATE project_meta SET schema_version=3;")
    before = db.read_bytes()
    monkeypatch.setattr(mcp_tools, "WRITES_ENABLED", False)
    assert mcp_tools.save_checkpoint(project_root, {"task": "x"})["error"]["code"] == "writes_disabled"
    assert db.read_bytes() == before
    assert mcp_tools.get_project_policy(project_root)["ok"]
    assert db.read_bytes() == before
    monkeypatch.setattr(server, "build_server", lambda *a, **kw: type("Dummy", (), {"run": lambda mode: None}))
    server.run_stdio(project_root)
    assert db.read_bytes() == before
    for args in (["config", "show"], ["branch", "list"], ["module", "list"], ["graph"],
                 ["node", "list"], ["run", "list"], ["plan", "list"], ["artifact", "list"],
                 ["module", "register", "1.数据质控", "--dry-run"]):
        assert cli_env("--json", *args).exit_code == 0, args
        assert db.read_bytes() == before, args
