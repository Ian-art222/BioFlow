from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

from bioflow.core.errors import ConflictError
from bioflow.mcp import tools
from bioflow.services import approvals, branches, nodes, plans
from tests.conftest import make_node, make_run
from tests.e2e.test_mcp import _decode


def test_find_nodes_scopes_ambiguous_names(project_root, session, qc_chain):
    other = make_node(session, "2.细胞聚类", "QC")
    result = tools.find_nodes(project_root, query="qc", limit=1)
    assert result["data"]["total"] == 2
    assert result["data"]["truncated"] is True
    scoped = tools.find_nodes(project_root, query="qc", module="2.细胞聚类")
    assert [node["id"] for node in scoped["data"]["nodes"]] == [other]
    assert tools.find_nodes(project_root, module="absent")["error"]["code"] == "not_found"
    assert tools.find_nodes(project_root, query="absent")["data"]["nodes"] == []


def test_approval_summary_reports_scope_and_stale_plan(project_root, session, qc_chain):
    harmony = branches.create_branch(session, name="Harmony", tips=[qc_chain["deg"]])
    branches.create_branch(session, name="Annotation", tips=[qc_chain["annotation"]])
    prepared = approvals.prepare_approval(session, tools.APPROVAL_SPEC_ADAPTER.validate_python({"kind": "prune", "branches": ["Harmony"]}))
    assert prepared["approvable"] is True
    assert prepared["impact"]["shared_runs_preserved"] >= 1
    assert prepared["impact"]["files_deleted"] == 0
    assert session.repo.branch(harmony["branch"]["id"])["status"] == "exploratory"
    assert session.repo.run(qc_chain["deg"])["review_status"] == "exploratory"

    plan_id = prepared["plan_id"]
    revision = session.revision
    assert tools.get_plan_approval(project_root, plan_id)["data"] == prepared
    assert session.revision == revision
    branches.create_branch(session, name="Shared tip", tips=[qc_chain["deg"]])
    stale = tools.get_plan_approval(project_root, plan_id)["data"]
    assert stale["approvable"] is False
    assert "approve_argv" not in stale
    with pytest.raises(ConflictError):
        plans.approve_plan(session, plan_id)
    conflict = approvals.prepare_approval(session, tools.APPROVAL_SPEC_ADAPTER.validate_python({"kind": "prune", "branches": ["Harmony"]}))
    assert conflict["approvable"] is False
    assert conflict["conflicts"]
    assert "plan_id" not in conflict


def test_mcp_approval_obeys_readonly_and_limits_scope(project_root, session, qc_chain, monkeypatch):
    prepared = nodes.invalidate_run(session, qc_chain["qc"], "QC error")["plan"]
    monkeypatch.setattr(tools, "WRITES_ENABLED", False)
    assert tools.get_plan_approval(project_root, prepared["id"])["ok"]
    denied = tools.prepare_approval(project_root, {"kind": "invalidate", "run_id": qc_chain["qc"], "reason": "QC"})
    assert denied["error"]["code"] == "writes_disabled"
    monkeypatch.setattr(tools, "WRITES_ENABLED", True)
    assert tools.prepare_approval(project_root, {"kind": "purge"})["error"]["code"] == "approval_required"
    with pytest.raises(ValueError):
        tools.APPROVAL_SPEC_ADAPTER.validate_python({"kind": "purge"})


def test_stdio_compares_branches_and_hands_off_to_cli(project_root, session, live_chain):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    cca_node = make_node(session, "2.细胞聚类", "CCA")
    cca = make_run(session, cca_node, inputs=[live_chain["qc"]], method="CCA", params={"anchors": 5})
    harmony = branches.create_branch(session, name="Harmony", tips=[live_chain["deg"]])
    branches.create_branch(session, name="CCA", tips=[cca])
    env = dict(os.environ)
    cli = [sys.executable, "-m", "bioflow.cli.main"]
    params = StdioServerParameters(command=cli[0], args=[*cli[1:], "--project", str(project_root), "mcp"], env=env)

    async def call_cli(argv):
        process = await asyncio.create_subprocess_exec(
            *cli, "--json", *argv[1:], stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
        )
        stdout, stderr = await process.communicate()
        assert process.returncode == 0, (stdout, stderr)
        return json.loads(stdout)["data"]

    async def scenario():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                result = _decode(await client.call_tool("find_nodes", {"query": "cca", "module": "2.细胞聚类"}))
                assert result["data"]["nodes"][0]["id"] == cca_node
                result = _decode(await client.call_tool(
                    "compare_branches", {"branches": [harmony["branch"]["id"], "CCA"]},
                ))
                assert result["data"]["shared_run_ids"] == [live_chain["qc"]]
                cca_run = next(run for run in result["data"]["branches"][1]["runs"] if run["run_id"] == cca)
                assert cca_run["params"] == {"anchors": 5}
                assert cca_run["upstream_run_ids"] == [live_chain["qc"]]

                request = {"kind": "accept", "branch": "Harmony"}
                denied = await client.call_tool("prepare_approval", {"request": request})
                assert denied.is_error and not denied.structured_content["ok"]
                prepared = approvals.prepare_approval(session, tools.APPROVAL_SPEC_ADAPTER.validate_python(request))
                assert prepared["approvable"] is True
                assert session.repo.branch(harmony["branch"]["id"])["status"] == "exploratory"
                shown = await call_cli(prepared["review_argv"])
                assert shown["id"] == prepared["plan_id"]
                assert shown["digest"] == prepared["digest"]

                approved = await call_cli(prepared["approve_argv"])
                applied = _decode(await client.call_tool(
                    prepared["apply_tool"], {"approved_plan_token": approved["token"]},
                ))
                assert applied["data"]["branch"]["status"] == "accepted"
                replay = _decode(await client.call_tool(
                    prepared["apply_tool"], {"approved_plan_token": approved["token"]},
                ))
                assert replay["error"]["code"] == "state_conflict"
                assert session.repo.branch_by_name("CCA")["status"] == "exploratory"

    asyncio.run(asyncio.wait_for(scenario(), timeout=120))
