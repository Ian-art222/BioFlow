"""Broad CLI coverage: every command in JSON and human mode, plus argument errors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from bioflow.cli.main import app
from tests.conftest import json_payload, write_file


@pytest.fixture
def specs(tmp_path: Path):
    directory = tmp_path / "specs"
    directory.mkdir()

    def write(name: str, payload) -> str:
        path = directory / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return str(path)

    return write


def test_version_flag() -> None:
    result = CliRunner().invoke(app, ["--version"])
    assert "bioflow" in result.stdout


def test_init_new_project_with_space_and_chinese(tmp_path: Path) -> None:
    runner = CliRunner()
    root = tmp_path / "红花 单细胞"
    root.mkdir()
    (root / "1.分析模块").mkdir()
    (root / "agent.md").write_text("已有约束", encoding="utf-8")

    dry = runner.invoke(app, ["--project", str(root), "--json", "init", "--dry-run"])
    assert dry.exit_code == 0
    assert json_payload(dry)["data"]["dry_run"] is True
    assert not (root / "bioflow.yaml").exists()

    real = runner.invoke(app, ["--project", str(root), "init", "--agents-snippet"])
    assert real.exit_code == 0
    assert "已初始化" in real.stdout
    assert (root / "bioflow.yaml").exists()
    assert (root / "AGENTS.bioflow.md").exists()
    assert (root / "agent.md").read_text(encoding="utf-8") == "已有约束"
    assert not (root / "1.分析模块" / "1.Script").exists()  # modules are never auto-prepared

    again = runner.invoke(app, ["--project", str(root), "--json", "init"])
    assert json_payload(again)["data"]["already_initialized"] is True


def test_init_refuses_foreign_config(tmp_path: Path) -> None:
    root = tmp_path / "foreign"
    root.mkdir()
    (root / "bioflow.yaml").write_text("name: other\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["--project", str(root), "--json", "init"])
    assert result.exit_code == 4
    assert json_payload(result)["error"]["code"] == "state_conflict"


def test_config_show(cli_env, session) -> None:
    payload = json_payload(cli_env("--json", "config", "show"))
    assert payload["data"]["directories"]["protected"] == ["Database"]
    human = cli_env("config", "show")
    assert human.exit_code == 0


def test_module_commands(cli_env, project_root: Path) -> None:
    (project_root / "3.富集分析").mkdir()
    dry = cli_env("--json", "module", "register", "3.富集分析", "--dry-run")
    assert json_payload(dry)["data"]["action"] == "would_register"
    registered = cli_env("--json", "module", "register", "3.富集分析", "--profile", "scRNA-seq")
    module_id = json_payload(registered)["data"]["module"]["id"]
    prepared = cli_env("--json", "module", "prepare", module_id)
    assert json_payload(prepared)["data"]["created"]
    assert cli_env("module", "list").exit_code == 0
    assert cli_env("--json", "module", "prepare", "不存在").exit_code == 3
    assert cli_env("--json", "module", "register", "1.数据质控/1.Script").exit_code == 2
    assert cli_env("--json", "module", "register", "Database").exit_code == 5


def test_node_and_run_commands(cli_env, session, project_root: Path, specs) -> None:
    dry = cli_env(
        "--json", "node", "create", "--module", "1.数据质控", "--name", "QC", "--method-type", "Seurat", "--dry-run"
    )
    assert json_payload(dry)["data"]["dry_run"] is True
    created = cli_env("--json", "node", "create", "--module", "1.数据质控", "--name", "QC")
    node = json_payload(created)["data"]["node"]["id"]
    assert json_payload(cli_env("--json", "node", "create", "--module", "1.数据质控", "--name", "QC"))[
        "data"
    ]["already_exists"]

    write_file(project_root, "1.数据质控/1.Script/01.Script-QC.R", "# 1. 读取数据\n")
    run_spec = specs(
        "run.json",
        {
            "method": "Seurat",
            "script": {"path": "1.数据质控/1.Script/01.Script-QC.R"},
            "parameters": {"min_cells": 3},
            "command": ["Rscript", "x.R"],
        },
    )
    registered = cli_env("--json", "run", "register", "--node", node, "--spec", run_spec)
    run = json_payload(registered)["data"]["run"]["id"]

    write_file(project_root, "1.数据质控/4.Result/qc.rds")
    finish = specs(
        "finish.json",
        {
            "execution_status": "succeeded",
            "exit_code": 0,
            "outputs": [{"relpath": "1.数据质控/4.Result/qc.rds"}],
        },
    )
    finished = cli_env("--json", "run", "finish", run, "--spec", finish)
    assert json_payload(finished)["data"]["run"]["validity"] == "valid"
    # finishing twice is refused
    assert cli_env("--json", "run", "finish", run, "--spec", finish).exit_code == 4

    assert json_payload(cli_env("--json", "run", "inspect", run))["data"]["run"]["id"] == run
    assert json_payload(cli_env("--json", "run", "list", "--module", "1.数据质控", "--validity", "valid"))["data"]
    assert "QC" in cli_env("run", "list").stdout
    assert "QC" in cli_env("node", "list").stdout
    assert json_payload(cli_env("--json", "graph", "--format", "json"))["data"]["nodes"]
    assert "依赖图" in cli_env("graph").stdout
    assert cli_env("--json", "graph", "--format", "svg").exit_code == 2


def test_bad_spec_files(cli_env, session, tmp_path: Path, specs) -> None:
    node = json_payload(cli_env("--json", "node", "create", "--module", "1.数据质控", "--name", "X"))[
        "data"
    ]["node"]["id"]
    assert cli_env("--json", "run", "register", "--node", node, "--spec", "missing.json").exit_code == 2
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert cli_env("--json", "run", "register", "--node", node, "--spec", str(broken)).exit_code == 2
    wrong_fields = specs("wrong.json", {"method": "x", "unknown": 1})
    assert cli_env("--json", "run", "register", "--node", node, "--spec", wrong_fields).exit_code == 2
    valid = specs("ok.json", {"method": "x"})
    assert cli_env("--json", "run", "register", "--node", "no-such-node", "--spec", valid).exit_code == 3


def test_invalidate_alias_and_modes(cli_env, session, qc_chain) -> None:
    preview = cli_env("--json", "node", "invalidate", qc_chain["deg"], "--reason", "阈值错误", "--dry-run")
    assert len(json_payload(preview)["data"]["affected_runs"]) == 1
    human = cli_env("run", "invalidate", qc_chain["deg"], "--reason", "阈值错误", "--dry-run")
    assert human.exit_code == 0
    both = cli_env(
        "--json", "run", "invalidate", qc_chain["deg"], "--reason", "x", "--dry-run", "--prepare"
    )
    assert both.exit_code == 2


def test_branch_and_plan_commands(cli_env, session, live_chain) -> None:
    created = cli_env(
        "--json", "branch", "create", "--name", "anno", "--tip", live_chain["annotation"], "--module", "2.细胞聚类"
    )
    assert json_payload(created)["data"]["branch"]["name"] == "anno"
    assert cli_env("--json", "branch", "create", "--name", "anno", "--tip", live_chain["deg"]).exit_code == 4
    assert cli_env("--json", "branch", "create", "--name", "empty").exit_code == 2
    assert "anno" in cli_env("branch", "list").stdout
    assert json_payload(cli_env("--json", "branch", "show", "anno"))["data"]["usable"] is True
    assert cli_env("--json", "branch", "compare", "anno").exit_code == 2
    assert cli_env("--json", "branch", "compare", "anno", "anno").exit_code == 0

    prepared = json_payload(cli_env("--json", "branch", "accept", "anno", "--prepare"))["data"]["plan"]
    token = json_payload(cli_env("--json", "plan", "approve", prepared["id"]))["data"]
    applied = cli_env(
        "--json", "plan", "apply", prepared["id"], "--digest", prepared["digest"], "--token", token["token"]
    )
    assert json_payload(applied)["data"]["branch"]["status"] == "accepted"
    assert cli_env("plan", "list").exit_code == 0
    assert json_payload(cli_env("--json", "plan", "show", prepared["id"]))["data"]["id"] == prepared["id"]
    again = cli_env("--json", "branch", "accept", "anno")
    assert json_payload(again)["data"]["already_accepted"] is True

    cli_env("--json", "branch", "create", "--name", "deg", "--tip", live_chain["deg"])
    assert cli_env("--json", "branch", "prune", "deg").exit_code == 2
    dry = cli_env("--json", "branch", "prune", "deg", "--dry-run")
    assert json_payload(dry)["data"]["executable"] is True
    assert cli_env("--json", "branch", "prune", "deg", "--keep", "deg", "--dry-run").exit_code == 2
    prune = json_payload(cli_env("--json", "branch", "prune", "deg", "--prepare"))["data"]["plan"]
    result = cli_env("--json", "plan", "apply", prune["id"], "--digest", prune["digest"])
    assert json_payload(result)["data"]["branches_rejected"] == ["deg"]


def test_prune_conflict_reports_blocked(cli_env, session, qc_chain) -> None:
    cli_env("--json", "branch", "create", "--name", "qc-only", "--tip", qc_chain["qc"])
    cli_env("--json", "branch", "create", "--name", "cluster", "--tip", qc_chain["cluster"])
    blocked = cli_env("--json", "branch", "prune", "qc-only", "--prepare")
    assert json_payload(blocked)["data"]["blocked"] is True
    assert cli_env("branch", "prune", "qc-only", "--dry-run").exit_code == 0


def test_artifact_commands(cli_env, session, qc_chain, project_root: Path, specs) -> None:
    write_file(project_root, "2.细胞聚类/2.Figure/umap.pdf", "pdf")
    spec = specs("artifact.json", {"relpath": "2.细胞聚类/2.Figure/umap.pdf", "kind": "figure"})
    artifact_id = json_payload(cli_env("--json", "artifact", "register", "--spec", spec))["data"]["id"]
    listed = cli_env("--json", "artifact", "list")
    assert any(a["id"] == artifact_id for a in json_payload(listed)["data"])
    assert cli_env("artifact", "list").exit_code == 0
    assert cli_env("--json", "artifact", "list", "--run", qc_chain["deg"], "--valid-only").exit_code == 0
    assert cli_env("--json", "artifact", "archive").exit_code == 2

    dry = cli_env("--json", "artifact", "archive", "--run", qc_chain["deg"], "--dry-run")
    assert json_payload(dry)["data"]["candidates"]
    prepared = json_payload(
        cli_env("--json", "artifact", "archive", "--run", qc_chain["deg"], "--prepare")
    )["data"]["plan"]
    result = cli_env("--json", "plan", "apply", prepared["id"], "--digest", prepared["digest"])
    assert json_payload(result)["data"]["status"] == "applied"

    archived_id = next(
        a["id"]
        for a in json_payload(cli_env("--json", "artifact", "list"))["data"]
        if a["storage_status"] == "archived"
    )
    before = session.revision, session.repo.plans(), session.repo.events()
    preview = cli_env("--json", "artifact", "restore", archived_id)
    assert json_payload(preview)["data"]["plan"] is None
    assert (session.revision, session.repo.plans(), session.repo.events()) == before
    restore = json_payload(cli_env("--json", "artifact", "restore", archived_id, "--prepare"))["data"][
        "plan"
    ]
    restored = cli_env("--json", "plan", "apply", restore["id"], "--digest", restore["digest"])
    assert json_payload(restored)["data"]["restored"]
    assert cli_env("--json", "artifact", "restore", artifact_id, "--prepare").exit_code == 4


def test_context_checkpoint_and_params(cli_env, session, qc_chain, specs) -> None:
    ctx = cli_env(
        "--json", "context", "--module", "2.细胞聚类", "--query", "Cluster", "--max-chars", "20000", "--top-k", "3"
    )
    assert json_payload(ctx)["data"]["current_runs"]
    assert cli_env("context").exit_code == 0

    checkpoint_spec = specs(
        "cp.json",
        {
            "session_key": "cli",
            "task": "测试任务",
            "module_id": session.repo.module_by_relpath("1.数据质控")["id"],
            "run_ids": [qc_chain["qc"]],
            "completed_steps": ["登记运行"],
        },
    )
    saved = json_payload(cli_env("--json", "checkpoint", "save", "--spec", checkpoint_spec))["data"]
    assert json_payload(cli_env("--json", "checkpoint", "show", "--id", saved["id"]))["data"]["task"]["task"] == "测试任务"
    assert cli_env("checkpoint", "show").exit_code == 0
    assert cli_env("--json", "checkpoint", "show", "--session-key", "nope").exit_code == 2

    assert json_payload(cli_env("--json", "params", "list", "--run", qc_chain["harmony"]))["data"]["runs"]
    assert cli_env("--json", "params", "list", "--module", "2.细胞聚类").exit_code == 0
    assert cli_env("params", "list").exit_code == 0
    event = specs(
        "pe.json",
        {"module_id": "1.数据质控", "key": "min_cells", "old_value": 3, "new_value": 5, "confirmed": True},
    )
    recorded = cli_env("--json", "params", "record", "--spec", event)
    assert json_payload(recorded)["data"]["confirmed"] is True


def test_progress_commands(cli_env, session, specs) -> None:
    assert json_payload(cli_env("--json", "progress", "adopt-template", "--dry-run"))["data"]["dry_run"]
    assert cli_env("--json", "progress", "adopt-template").exit_code == 0
    assert cli_env("--json", "progress", "adopt-template").exit_code == 4

    preview = cli_env(
        "--json", "progress", "preview", "--module", "1.数据质控", "--summary", "完成 QC", "--line", "- 记录 A"
    )
    assert json_payload(preview)["data"]["changed"] is True
    human = cli_env("progress", "preview", "--module", "1.数据质控", "--summary", "完成 QC", "--line", "- 记录 A")
    assert human.exit_code == 0
    assert cli_env("--json", "progress", "preview", "--module", "1.数据质控").exit_code == 7

    spec = specs(
        "progress.json",
        {"module_id": "1.数据质控", "summary_line": "完成 QC", "section_lines": ["- 记录 A"]},
    )
    plan = json_payload(cli_env("--json", "progress", "preview", "--spec", spec, "--prepare"))["data"]["plan"]
    applied = cli_env("--json", "progress", "apply", "--plan", plan["id"], "--digest", plan["digest"])
    assert json_payload(applied)["data"]["written"] is True
    assert "完成 QC" in (session.root / "Project_Progress.txt").read_text(encoding="utf-8")


def test_validate_doctor_backup_gc(cli_env, session, qc_chain, tmp_path: Path) -> None:
    assert json_payload(cli_env("--json", "validate"))["data"]["summary"]["pass"] >= 1
    assert "规范校验" in cli_env("validate").stdout
    assert cli_env("--json", "validate", "--run", qc_chain["qc"]).exit_code == 0
    assert cli_env("--json", "validate", "--module", "2.细胞聚类").exit_code == 0

    assert json_payload(cli_env("--json", "doctor"))["data"]["ok"] is True
    assert "BioFlow doctor" in cli_env("doctor").stdout
    destination = tmp_path / "backup.sqlite"
    assert cli_env("--json", "backup", "--to", str(destination)).exit_code == 0
    assert destination.exists()

    assert cli_env("--json", "gc").exit_code == 0
    assert "永久回收" in cli_env("gc").stdout


def test_mcp_requires_explicit_project(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["mcp"])
    assert result.exit_code == 2


def test_p1_cli_commands(cli_env, session, live_chain) -> None:
    stats = json_payload(cli_env("--json", "index", "stats"))["data"]
    assert stats["fts_available"] is True
    assert cli_env("--json", "index", "rebuild").exit_code == 0

    collected = json_payload(
        cli_env("--json", "env", "collect", "--run", live_chain["qc"], "--probe", "platform")
    )["data"]
    assert collected["observations"][0]["status"] == "observed"
    listed = json_payload(cli_env("--json", "env", "list", "--run", live_chain["qc"]))["data"]
    assert listed["observations"]

    recovered = json_payload(cli_env("--json", "recover"))["data"]
    assert recovered["items"] == []

    mermaid = cli_env("graph", "--format", "mermaid")
    assert mermaid.exit_code == 0
    assert "flowchart LR" in mermaid.stdout

    deep = cli_env("--json", "validate", "--run", live_chain["qc"], "--deep")
    assert deep.exit_code == 0

    inspection = json_payload(cli_env("--json", "progress", "inspect"))["data"]
    assert "supported" in inspection


def test_project_must_be_absolute(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["--project", "relative/path", "--json", "status"])
    assert result.exit_code == 2


def test_global_options_accepted_after_subcommand(project_root: Path, monkeypatch, capsys) -> None:
    """The console entry point moves --project / --json to the front."""
    import bioflow.cli.main as cli_main

    assert cli_main.reorder_global_options(["status", "--json"]) == ["--json", "status"]
    assert cli_main.reorder_global_options(["-p", "/a", "status"]) == ["-p", "/a", "status"]
    assert cli_main.reorder_global_options(["branch", "compare", "a", "--project=/b", "b"]) == [
        "--project=/b",
        "branch",
        "compare",
        "a",
        "b",
    ]
    assert cli_main.reorder_global_options(["context", "--query", "x"]) == [
        "context",
        "--query",
        "x",
    ]

    monkeypatch.setattr(
        "sys.argv", ["bioflow", "status", "--json", "--project", str(project_root)]
    )
    with pytest.raises(SystemExit) as excinfo:
        cli_main.main()
    assert excinfo.value.code in (0, None)
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["project_id"]


def test_params_preview_then_apply(project_root, session):
    runner = CliRunner()
    prefix = ["--project", str(project_root), "--json"]
    doc = write_file(project_root, "Project_Parameters.txt", "## 1.数据质控\nold\n")
    args = prefix + ["params", "preview", "--module", "1.数据质控", "--section", "new"]
    assert runner.invoke(app, args).exit_code != 0
    write_file(project_root, "Database/Project_Parameters_example.txt", "template")
    request = runner.invoke(app, args + ["--prepare"])
    assert request.exit_code == 0, request.stdout
    assert doc.read_text().endswith("old\n")
    plan = json_payload(request)["data"]["plan"]
    apply = prefix + ["plan", "apply", plan["id"], "--digest"]
    assert runner.invoke(app, apply + ["wrong"]).exit_code != 0
    assert doc.read_text().endswith("old\n")
    assert runner.invoke(app, apply + [plan["digest"]]).exit_code == 0
    assert doc.read_text() == "## 1.数据质控\nnew\n"
