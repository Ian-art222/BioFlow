import asyncio
import os
import sys

import pytest

from bioflow.core.errors import BioFlowError, ConflictError, SafetyError
from bioflow.core.models import HandoffFinish, HandoffStart
from bioflow.mcp import tools
from bioflow.services import nodes


def test_atomic_handoff(project_root, session, qc_chain, monkeypatch):
    node = session.repo.run(qc_chain["cluster"])["node_id"]
    job = dict(scheduler="external", job_id="33", status="RUNNING", observed_at="2026-12-11T01:00:00Z")
    start = dict(session_key="test", idempotency_key="start", observation=job,
                 inputs=[{"run_id": qc_chain["qc"]}], next_steps=["check"])
    revision = session.revision
    bad = dict(start, observation=dict(job, log_path="../outside"))
    assert tools.start_handoff(project_root, node, start)["error"]["code"] == "approval_required"
    with pytest.raises(SafetyError):
        nodes.start_handoff(session, node, HandoffStart(**bad))
    assert session.revision == revision and len(session.repo.runs()) == 5
    saved = nodes.start_handoff(session, node, HandoffStart(**start))
    rid = saved["run"]["id"]
    assert session.revision == revision + 1
    initial = session.repo.events(target_id=rid) + session.repo.events(target_id=saved["checkpoint_id"])
    assert {e["revision"] for e in initial} == {revision + 1}
    assert sorted(e["action"] for e in initial) == ["checkpoint_saved", "external_job_observed", "run_registered"]
    assert nodes.start_handoff(session, node, HandoffStart(**start))["replayed"]
    changed = dict(start, session_key="other")
    with pytest.raises(ConflictError):
        nodes.start_handoff(session, node, HandoffStart(**changed))
    assert session.revision == revision + 1
    handoff = tools.resume_session(project_root, "test")["data"]
    assert handoff["checkpoint_id"] == saved["checkpoint_id"]
    assert handoff["runs"][0]["run_id"] == rid
    final = dict(job, status="COMPLETED", observed_at="2026-12-11T02:00:00Z")
    finish = dict(idempotency_key="end", exit_code=0, observation=final)
    for invalid in [dict(finish, exit_code=1), dict(finish, observation=dict(final, job_id="34")),
                    dict(finish, observation=dict(final, observed_at="2026-12-11T00:00:00Z"))]:
        assert not tools.finish_handoff(project_root, rid, invalid)["ok"]
        with pytest.raises((BioFlowError, ValueError)):
            nodes.finish_handoff(session, rid, HandoffFinish(**invalid))
        assert session.repo.external_jobs(run_id=rid)[0]["status"] == "RUNNING"
        assert session.revision == revision + 1
    assert nodes.finish_handoff(session, rid, HandoffFinish(**finish))["job"]["status"] == "COMPLETED"
    assert nodes.finish_handoff(session, rid, HandoffFinish(**finish))["replayed"]
    assert session.revision == revision + 2
    events = session.repo.events(target_id=rid)
    assert sorted(e["action"] for e in events if e["revision"] == revision + 2) == [
        "external_job_observed", "run_finished",
    ]
    replay = nodes.start_handoff(session, node, HandoffStart(**start))
    assert replay["job"]["status"] == "COMPLETED"
    assert replay["run"]["execution_status"] == "succeeded"
    assert session.revision == revision + 2
    monkeypatch.setattr(tools, "WRITES_ENABLED", False)
    assert tools.start_handoff(project_root, node, start)["error"]["code"] == "writes_disabled"
    assert tools.finish_handoff(project_root, rid, finish)["error"]["code"] == "writes_disabled"


def test_agent_stdio(project_root, session, qc_chain):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def scenario():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "bioflow.cli.main", "--project", str(project_root), "mcp", "--agent"],
            env=dict(os.environ),
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            assert {t.name for t in (await client.list_tools()).tools} == {
                "get_context", "start_handoff", "finish_handoff", "resume_session",
            }
            reply = await client.call_tool("get_context", {"query": "QC", "target_node": "Cluster"})
            data = reply.structured_content["data"]
            assert data["targets"]["nodes"][0]["logical_name"] == "Cluster"
            assert data["current_artifacts"][0]["artifact_id"]
    asyncio.run(scenario())


def test_repeated_observation_does_not_hide_finish(project_root, session, qc_chain):
    node = session.repo.run(qc_chain["cluster"])["node_id"]
    job = dict(scheduler="external", job_id="42", status="DONE", observed_at="2026-12-11T01:00:00Z")
    start = dict(session_key=" test ", idempotency_key="key1", observation=job)
    result = nodes.start_handoff(session, node, HandoffStart(**start))
    rid = result["run"]["id"]
    checkpoint = session.repo.latest_checkpoint("test")
    assert checkpoint["id"] == result["checkpoint_id"]
    revision = session.revision
    finish = dict(idempotency_key="key2", observation=job, exit_code=0)
    reply = nodes.finish_handoff(session, rid, HandoffFinish(**finish))
    assert reply["observation_result"] == "unchanged"
    assert session.revision == revision + 1
    events = session.repo.events(target_id=rid)
    assert sum(e["action"] == "external_job_observed" for e in events) == 1
    assert sum(e["action"] == "run_finished" for e in events) == 1
    replay = nodes.start_handoff(session, node, HandoffStart(**start))
    assert replay["run"]["execution_status"] == "succeeded"
    assert replay["checkpoint_id"] == result["checkpoint_id"]
    assert session.revision == revision + 1
