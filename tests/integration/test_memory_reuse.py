import json

import pytest

from bioflow.core.errors import BioFlowError
from bioflow.core.models import CheckpointSpec
from bioflow.mcp import tools
from bioflow.services import checkpoints, context_delta
from tests.integration.test_task_memory import memory, save


def test_memory_checkpoint_scope_and_delta(session, qc_chain, monkeypatch, cli_env):
    save(session, run_ids=[qc_chain["qc"]])
    first = memory(session, since="start")
    spec = dict(task="review", session_key="daily", run_ids=[qc_chain["qc"]], next_steps=["next"])
    ctx = tools.get_context(session.root, session_key="daily", since="start")["data"]
    for other in (
        {"task": "other"},
        {"session_key": "other"},
        {"module_id": session.repo.modules()[0]["id"]},
    ):
        with pytest.raises(BioFlowError):
            checkpoints.save_checkpoint(session, CheckpointSpec.model_validate({**spec, **other}), memory_token=first["token"])
    with pytest.raises(BioFlowError):
        checkpoints.save_checkpoint(session, CheckpointSpec.model_validate(spec), memory_token=ctx["token"])
    record = checkpoints.save_checkpoint(
        session, CheckpointSpec.model_validate(spec), memory_token=first["token"], context_token=ctx["token"]
    )
    assert (
        record["id"] and "_memory_marks" not in str(record) and "_context_marks" not in str(record)
    )
    monkeypatch.setattr(context_delta, "baselines", context_delta.Baselines())
    refreshed = memory(session, since="checkpoint")
    assert refreshed["kind"] == "delta" and refreshed["set"]["next_steps"] == ["next"]
    assert "runs" not in refreshed["set"]
    assert (
        tools.get_context(session.root, session_key="daily", since="checkpoint")["data"]["kind"]
        == "delta"
    )
    cli = cli_env(
        "--json", "checkpoint", "memory", "--session-key", "daily", "--since", "checkpoint"
    )
    assert json.loads(cli.stdout)["data"] == refreshed


def test_memory_snapshot_file_across_process(session, qc_chain, cli_env, tmp_path):
    save(session, run_ids=[qc_chain["qc"]])
    args = ("--json", "checkpoint", "memory", "--session-key", "daily")
    baseline = tmp_path / "memory.json"
    baseline.write_text(cli_env(*args, "--since", "start").stdout)
    save(session, run_ids=[qc_chain["qc"]], open_errors=["check"])
    result = json.loads(cli_env(*args, "--since-file", str(baseline)).stdout)["data"]
    assert result["kind"] == "delta" and result["set"]["open_errors"] == ["check"]
    assert cli_env(*args, "--since-file", str(baseline), "--max-chars", "1000").exit_code
