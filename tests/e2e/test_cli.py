from __future__ import annotations

import json
from pathlib import Path

from bioflow.services import branches as branches_service
from tests.conftest import json_payload


def test_status_json_envelope(cli_env, session, qc_chain) -> None:
    result = cli_env("--json", "status")
    assert result.exit_code == 0
    payload = json_payload(result)
    assert payload["ok"] is True
    assert payload["revision"] >= 1
    assert payload["data"]["counts"]["runs"] == 5


def test_invalidate_requires_explicit_mode(cli_env, session, qc_chain) -> None:
    result = cli_env("--json", "run", "invalidate", qc_chain["qc"], "--reason", "错误")
    assert result.exit_code == 2
    payload = json_payload(result)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "usage_error"


def test_invalidate_dry_run_does_not_change_state(cli_env, session, qc_chain) -> None:
    result = cli_env(
        "--json", "run", "invalidate", qc_chain["qc"], "--reason", "错误", "--dry-run"
    )
    assert result.exit_code == 0
    payload = json_payload(result)
    assert len(payload["data"]["affected_runs"]) == 5
    session.close()
    from bioflow.runtime import Session

    s2 = Session.open(project=str(session.root))
    assert s2.repo.run(qc_chain["qc"])["validity"] == "valid"
    s2.close()


def test_unknown_project_exit_code(project_root: Path) -> None:
    from typer.testing import CliRunner

    from bioflow.cli.main import app

    runner = CliRunner()
    result = runner.invoke(
        app, ["--project", str(project_root / "nope"), "--json", "status"], catch_exceptions=False
    )
    assert result.exit_code == 3
    assert json.loads(result.stdout)["error"]["code"] == "not_found"


def test_plan_flow_end_to_end(cli_env, session, qc_chain) -> None:
    prepared = cli_env(
        "--json", "run", "invalidate", qc_chain["deg"], "--reason", "阈值不合理", "--prepare"
    )
    assert prepared.exit_code == 0
    plan = json_payload(prepared)["data"]["plan"]
    applied = cli_env("--json", "plan", "apply", plan["id"], "--digest", plan["digest"])
    assert applied.exit_code == 0
    assert json_payload(applied)["data"]["count"] == 1


def test_graph_dot_output(cli_env, session, qc_chain) -> None:
    result = cli_env("graph", "--format", "dot")
    assert result.exit_code == 0
    assert "digraph bioflow" in result.stdout


def test_gc_is_informational(cli_env, session) -> None:
    result = cli_env("--json", "gc")
    assert result.exit_code == 0
    data = json_payload(result)["data"]
    assert data["blocked"] is False
    assert "永久回收" in data["note"]


def test_validate_output(cli_env, session, qc_chain) -> None:
    result = cli_env("--json", "validate", "--module", "2.细胞聚类")
    assert result.exit_code == 0
    payload = json_payload(result)
    assert payload["data"]["summary"]["pass"] >= 1
    assert any(c["status"] == "manual" for c in payload["data"]["checks"]) or payload["data"]["checks"]


def test_artifact_archive_dry_run_cli(cli_env, session, qc_chain) -> None:
    branches_service.create_branch(session, name="deg", tips=[qc_chain["deg"]])
    result = cli_env("--json", "artifact", "archive", "--branch", "deg", "--dry-run")
    assert result.exit_code == 0
    data = json_payload(result)["data"]
    assert data["candidates"]
    assert data["target_runs"]


def test_context_cli_hides_invalidated(cli_env, session, qc_chain) -> None:
    prepared = cli_env(
        "--json", "run", "invalidate", qc_chain["qc"], "--reason", "方法错误", "--prepare"
    )
    plan = json_payload(prepared)["data"]["plan"]
    cli_env("--json", "plan", "apply", plan["id"], "--digest", plan["digest"])
    result = cli_env("--json", "context", "--query", "QC")
    data = json_payload(result)["data"]
    assert all(r["validity"] == "valid" for r in data["current_runs"])
    history = cli_env("--json", "context", "--query", "QC", "--include-history")
    assert json_payload(history)["data"]["history_included"] is True


def test_module_register_missing_dir_exit_code(cli_env, session) -> None:
    result = cli_env("--json", "module", "register", "9.不存在")
    assert result.exit_code == 3
    assert json_payload(result)["error"]["code"] == "not_found"


def test_human_status_rendering(cli_env, session, qc_chain) -> None:
    result = cli_env("status")
    assert result.exit_code == 0
    assert "BioFlow 项目" in result.stdout
