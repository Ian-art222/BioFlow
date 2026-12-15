from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import jsonschema
import pytest

from bioflow.core.errors import ConflictError, SafetyError
from bioflow.core.models import CheckpointSpec, ExternalJobObservationSpec, FinishSpec, RunSpec
from bioflow.mcp import tools
from bioflow.runtime import Session
from bioflow.services import checkpoints, external_jobs, nodes
from tests.e2e.test_mcp import _decode

JOB = {"scheduler": "slurm:test", "job_id": "100_3"}
LOG_PATH = "1.数据质控/4.Result/slurm-100_3.out"
FIRST_OBSERVATION = {
    **JOB, "status": "PENDING", "log_path": LOG_PATH, "observed_at": "2026-12-11T01:00:00Z",
}


def observe(session, rid, observation):
    return external_jobs.record_job_observation(session, rid, ExternalJobObservationSpec(**observation))


def test_job_observations_handle_out_of_order_and_retried_calls(project_root, session, qc_chain):
    run_id = qc_chain["qc"]
    first = observe(session, run_id, FIRST_OBSERVATION)
    assert first["observation_result"] == "recorded"
    latest = {**JOB, "status": "RUNNING", "observed_at": "2026-12-11T09:05:00+08:00"}
    running = observe(session, run_id, latest)
    assert running["job"]["log_path"] == LOG_PATH
    assert running["job"]["observed_at"].startswith("2026-12-11T01:05:00")
    revision = session.revision
    assert observe(session, run_id, latest)["observation_result"] == "unchanged"
    old = observe(session, run_id, FIRST_OBSERVATION)
    assert old["observation_result"] == "stale"
    assert old["job"]["status"] == "RUNNING"
    with pytest.raises(ConflictError):
        observe(session, run_id, {**latest, "status": "FAILED"})
    assert session.revision == revision
    assert sum(event["action"] == "external_job_observed" for event in session.repo.events(target_id=run_id)) == 2


def test_job_paths_and_readonly_guard(project_root, session, qc_chain, monkeypatch):
    run_id = qc_chain["qc"]
    assert tools.record_job_observation(project_root, run_id, FIRST_OBSERVATION)["error"]["code"] == "approval_required"
    (project_root / "shortcut").symlink_to(project_root.parent)
    for path in ("../outside.log", "shortcut/outside.log"):
        with pytest.raises(SafetyError):
            observe(session, run_id, {**FIRST_OBSERVATION,"log_path":path})
    observe(session, run_id, FIRST_OBSERVATION)
    monkeypatch.setattr(tools, "WRITES_ENABLED", False)
    revision = session.revision
    denied = tools.record_job_observation(project_root, run_id, FIRST_OBSERVATION)
    assert denied["error"]["code"] == "writes_disabled"
    assert tools.list_external_jobs(project_root, run_id=run_id)["data"]["jobs"][0]["job_id"] == JOB["job_id"]
    assert session.revision == revision


def test_external_ids_can_repeat_across_schedulers_and_runs(project_root, session, qc_chain):
    for run_id, scheduler in (
        (qc_chain["qc"], "slurm:a"),
        (qc_chain["qc"], "slurm:b"),
        (qc_chain["harmony"], "slurm:a"),
    ):
        reply = observe(
            session, run_id, {**JOB, "scheduler": scheduler, "status": "PENDING"},
        )
        assert reply["job"]["log_path"] is None

    matching = tools.list_external_jobs(project_root, scheduler="slurm:a", job_id=JOB["job_id"], limit=1)
    assert matching["data"]["truncated"] is True
    scoped = tools.list_external_jobs(project_root, run_id=qc_chain["harmony"], scheduler="slurm:a")
    assert [job["run_id"] for job in scoped["data"]["jobs"]] == [qc_chain["harmony"]]
    assert scoped["data"]["truncated"] is False


def exercise_job_handoff(project_root: Path, node_id: str, upstream_id: str) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = dict(os.environ)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "bioflow.cli.main", "--project", str(project_root), "mcp"],
        env=env,
    )

    async def call(client, tool, arguments):
        wire = await client.call_tool(tool, arguments)
        reply = _decode(wire)
        if tool in {"register_analysis", "record_job_observation", "save_checkpoint", "finish_analysis"}:
            assert wire.is_error and reply["error"]["code"] == "approval_required"
            return None
        assert reply["ok"], reply
        return reply["data"]

    async def scenario():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                catalog = await client.list_tools()
                schemas = {
                    tool.name: tool.model_dump(by_alias=True)["inputSchema"] for tool in catalog.tools
                }
                registration_request = {
                    "node_id": node_id,
                    "run_spec": {
                        "method": "synthetic external QC",
                        "inputs": [{"run_id": upstream_id}],
                        "parameters": {"resolution": 0.65},
                    },
                }
                jsonschema.validate(registration_request, schemas["register_analysis"])
                with pytest.raises(jsonschema.ValidationError):
                    jsonschema.validate(
                        {"node_id": node_id, "run_spec": {"params": {"resolution": 0.65}}},
                        schemas["register_analysis"],
                    )
                await call(client, "register_analysis", registration_request)
                with Session.open(project=project_root) as local:
                    run = nodes.register_run(local, node_id, RunSpec(**registration_request["run_spec"]))
                run_id = run["run"]["id"]
                await call(client, "record_job_observation", {
                    "run_id": run_id, "observation": FIRST_OBSERVATION,
                })
                with Session.open(project=project_root) as local:
                    registration = observe(local, run_id, FIRST_OBSERVATION)
                assert registration["job"]["status"] == "PENDING"
                checkpoint = {"checkpoint_spec": {
                    "session_key": "external-qc", "task": "Track the external QC job",
                    "run_ids": [run_id], "next_steps": ["Check the job observation"],
                }}
                jsonschema.validate(checkpoint, schemas["save_checkpoint"])
                with pytest.raises(jsonschema.ValidationError):
                    jsonschema.validate({"checkpoint_spec": {"run_id": run_id}}, schemas["save_checkpoint"])
                await call(client, "save_checkpoint", checkpoint)
                with Session.open(project=project_root) as local:
                    checkpoints.save_checkpoint(local, CheckpointSpec(**checkpoint["checkpoint_spec"]))

        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                resumed = await call(client, "resume_session", {"session_key": "external-qc"})
                assert resumed["next_steps"] == ["Check the job observation"]
                active = resumed["runs"][0]
                assert active["run_id"] == run_id
                assert active["parameters"] == {"resolution": 0.65}
                assert active["inputs"][0]["producing_run_id"] == upstream_id
                assert active["inputs"][0]["producing_run_version"] == 1
                assert active["inputs"][0]["available"] is True
                assert active["external_jobs"][0]["job_id"] == JOB["job_id"]
                assert "checkpoint" not in resumed
                lookup = await call(client, "list_external_jobs", JOB)
                assert lookup["jobs"][0]["log_path"] == LOG_PATH
                assert lookup["jobs"][0]["run_id"] == run_id
                await call(client, "record_job_observation", {
                    "run_id": run_id, "observation": {
                        **JOB, "status": "COMPLETED", "observed_at": "2026-12-11T02:00:00Z",
                    },
                })
                with Session.open(project=project_root) as local:
                    observe(local,run_id,{**JOB, "status": "COMPLETED", "observed_at": "2026-12-11T02:00:00Z"})
                inspected = await call(client, "inspect_node", {"run_id": run_id})
                assert inspected["external_jobs"][0]["status"] == "COMPLETED"
                assert inspected["external_jobs"][0]["log_path"] == LOG_PATH
                assert inspected["run"]["execution_status"] == "registered"
                assert inspected["run"]["validity"] == "unknown"
                resumed = await call(client, "resume_session", {"session_key": "external-qc"})
                assert resumed["runs"][0]["external_jobs"][0]["status"] == "COMPLETED"
                output = "1.数据质控/4.Result/continued.rds"
                (project_root / output).write_text("synthetic resumed output", encoding="utf-8")
                finish = {"run_id": run_id, "finish_spec": {
                    "execution_status": "succeeded", "exit_code": 0, "outputs": [{"relpath": output}],
                }}
                jsonschema.validate(finish, schemas["finish_analysis"])
                with pytest.raises(jsonschema.ValidationError):
                    jsonschema.validate(
                        {"run_id": run_id, "finish_spec": {"status": "succeeded"}},
                        schemas["finish_analysis"],
                    )
                await call(client, "finish_analysis", finish)
                with Session.open(project=project_root) as local:
                    nodes.finish_run(local, run_id, FinishSpec(**finish["finish_spec"]))
                resumed = await call(client, "resume_session", {"session_key": "external-qc"})
                finished = resumed["runs"][0]
                assert finished["execution_status"] == "succeeded"
                assert finished["exit_code"] == 0
                assert finished["outputs"][0]["relpath"] == output

    asyncio.run(asyncio.wait_for(scenario(), timeout=120))


def test_stdio_external_job_handoff(project_root, qc_chain):
    exercise_job_handoff(project_root, qc_chain["node_qc"], qc_chain["qc"])
