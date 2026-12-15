from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from bioflow.core.errors import ValidationFailure
from bioflow.core.models import CheckpointSpec, FinishSpec, RunSpec
from bioflow.mcp import tools as mcp_tools
from bioflow.services import branches as branches_service
from bioflow.services import checkpoints
from bioflow.services import nodes as nodes_service
from bioflow.services import plans as plans_service


def test_status_tool_matches_cli_semantics(project_root: Path, session, qc_chain) -> None:
    result = mcp_tools.get_project_status(project_root)
    assert result["ok"] is True
    assert result["data"]["counts"]["runs"] == 5


def test_context_tool_hides_invalidated(project_root: Path, session, qc_chain) -> None:
    preview = nodes_service.preview_invalidation(session, qc_chain["qc"], "错误")
    plan = plans_service.prepare_plan(
        session, kind="invalidate", request={"run_id": qc_chain["qc"]}, plan=preview
    )
    plans_service.apply_plan(session, plan["id"], digest=plan["digest"])
    result = mcp_tools.get_context(project_root, query="QC")
    assert result["ok"] is True
    assert all(r["validity"] == "valid" for r in result["data"]["current_runs"])


def test_forged_token_rejected(project_root: Path, session, qc_chain) -> None:
    result = mcp_tools.invalidate_node(project_root, "forged-token")
    assert result["ok"] is False
    assert result["error"]["code"] == "safety_refused"


def test_boolean_confirmation_is_not_authorisation(project_root: Path, session, qc_chain) -> None:
    """The invalidate tool takes a token only; passing confirmed=true is meaningless."""
    import inspect

    params = inspect.signature(mcp_tools.invalidate_node).parameters
    assert "confirmed" not in params
    assert "approved_plan_token" in params


def test_token_scoped_to_kind(project_root: Path, session, qc_chain) -> None:
    preview = nodes_service.preview_invalidation(session, qc_chain["deg"], "错误")
    plan = plans_service.prepare_plan(
        session, kind="invalidate", request={"run_id": qc_chain["deg"]}, plan=preview
    )
    token = plans_service.approve_plan(session, plan["id"])
    # a prune tool must reject an invalidate token
    result = mcp_tools.prune_branch(project_root, token["token"])
    assert result["ok"] is False
    assert result["error"]["code"] in {"scope_mismatch", "state_conflict"}


def test_token_applies_change(project_root: Path, session, qc_chain) -> None:
    preview = nodes_service.preview_invalidation(session, qc_chain["annotation"], "注释错误")
    plan = plans_service.prepare_plan(
        session, kind="invalidate", request={"run_id": qc_chain["annotation"]}, plan=preview
    )
    token = plans_service.approve_plan(session, plan["id"])
    result = mcp_tools.invalidate_node(project_root, token["token"])
    assert result["ok"] is True
    assert session.repo.run(qc_chain["annotation"])["validity"] == "invalidated"
    # token cannot be reused
    again = mcp_tools.invalidate_node(project_root, token["token"])
    assert again["ok"] is False


def test_accept_and_prune_tokens(project_root: Path, session, live_chain) -> None:
    branches_service.create_branch(session, name="cluster", tips=[live_chain["cluster"]])
    branches_service.create_branch(session, name="deg", tips=[live_chain["deg"]])
    prepared = branches_service.prepare_accept(session, "cluster")
    token = plans_service.approve_plan(session, prepared["plan"]["id"])
    accepted = mcp_tools.accept_branch(project_root, token["token"])
    assert accepted["ok"] is True

    preview = branches_service.preview_prune(session, ["deg"])
    assert preview["executable"] is True
    prune = plans_service.prepare_plan(
        session, kind="prune", request={"branches": ["deg"]}, plan=preview
    )
    token2 = plans_service.approve_plan(session, prune["id"])
    pruned = mcp_tools.prune_branch(project_root, token2["token"])
    assert pruned["ok"] is True
    assert session.repo.branch_by_name("deg")["status"] == "rejected"


def test_stdio_handshake_lists_tools(project_root: Path, session, qc_chain) -> None:
    """Real stdio transport: registration retry, scoped handoff and resumption."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "bioflow.cli.main", "--project", str(project_root), "mcp"],
        env=env,
    )
    module_qc = session.repo.module_by_relpath("1.数据质控")["id"]
    module_cluster = session.repo.module_by_relpath("2.细胞聚类")["id"]
    register = {
        "node_id": qc_chain["node_qc"],
        "run_spec": {"method": "QC retry", "idempotency_key": "qc-retry-e2e"},
    }

    async def scenario() -> None:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                tools = await client.list_tools()
                names = {tool.name for tool in tools.tools}
                assert {
                    "get_project_status",
                    "scan_project",
                    "get_dashboard",
                    "get_handoff",
                    "get_project_health",
                    "get_file_impact",
                    "get_context",
                    "get_checkpoint",
                    "preview_invalidation",
                    "inspect_documents",
                    "preview_parameters",
                    "invalidate_node",
                } <= names
                assert not any("purge" in name or "delete" in name for name in names)

                assert {"open_project", "create_branch"} <= names
                branch = _decode(await client.call_tool("create_branch", {
                    "name": "trial", "tips": [qc_chain["cluster"]],
                }))
                assert branch["error"]["code"] == "approval_required"
                branches_service.create_branch(session, name="trial", tips=[qc_chain["cluster"]])
                workspace = _decode(await client.call_tool("open_project", {"branch": "trial"}))
                assert workspace["data"]["context"]["project_summary"]["branch"]["name"] == "trial"

                lean = _decode(await client.call_tool("open_project", {"branch": "trial", "detail": "index"}))
                assert lean["data"]["context"]["artifacts_checked"] is False
                listed = _decode(await client.call_tool("get_context", {"detail": "index", "top_k": 1}))
                assert listed["data"]["next_cursor"] and "current_artifacts" not in listed["data"]
                summary = _decode(await client.call_tool("get_dashboard", {}))
                assert summary["ok"] and summary["data"]["counts"]["runs"] == 5
                impact = _decode(await client.call_tool("get_file_impact", {"limit": 1}))
                assert impact["ok"] and len(impact["data"]["items"]) == 1
                preview = _decode(await client.call_tool("scan_project", {"limit": 1}))
                assert preview["ok"] and preview["data"]["next_offset"] == 1
                result = await client.call_tool("get_project_status", {})
                payload = _decode(result)
                assert payload["ok"] is True

                tracked = _decode(await client.call_tool("get_context", {"since": "start"}))["data"]
                refresh = {"since": tracked["token"]}
                same = _decode(await client.call_tool("get_context", refresh))
                assert same["data"]["kind"] == "unchanged"
                compact_result = await client.call_tool("get_context", {"query": "QC"})
                compact_context = _decode(compact_result)["data"]
                full_context = _decode(await client.call_tool(
                    "get_context", {"query": "QC", "detail": "full"}
                ))["data"]
                assert "applicable_policy" not in compact_context
                assert "applicable_policy" in full_context
                assert [run["run_id"] for run in compact_context["current_runs"]] == [
                    run["run_id"] for run in full_context["current_runs"]
                ]
                assert [a["artifact_id"] for a in compact_context["current_artifacts"]] == [
                    a["artifact_id"] for a in full_context["current_artifacts"]
                ]
                assert "\n" not in compact_result.content[0].text

                first = _decode(await client.call_tool(
                    "get_context", {"detail": "summary", "top_k": 1}
                ))["data"]
                second = _decode(await client.call_tool(
                    "get_context", {"detail": "summary", "top_k": 1, "cursor": first["next_cursor"]}
                ))["data"]
                assert first["current_runs"][0]["run_id"] != second["current_runs"][0]["run_id"]
                assert "params" not in second["current_runs"][0]

                forged = await client.call_tool(
                    "invalidate_node", {"approved_plan_token": "nope"}
                )
                assert _decode(forged)["ok"] is False

                denied = await client.call_tool("register_analysis", register)
                assert denied.is_error and _decode(denied)["error"]["code"] == "approval_required"
                spec = RunSpec(**register["run_spec"])
                run_id = nodes_service.register_run(session, register["node_id"], spec)["run"]["id"]
                invalid_finish = _decode(await client.call_tool(
                    "finish_analysis", {"run_id": run_id, "finish_spec": {"exit_code": 1}}
                ))
                assert invalid_finish["error"]["code"] == "approval_required"
                with pytest.raises(ValidationFailure):
                    nodes_service.finish_run(session, run_id, FinishSpec(exit_code=1))
                checkpoint = {"task": "QC handoff", "session_key": "qc", "module_id": module_qc,
                              "run_ids": [run_id], "next_steps": ["Finish QC"]}
                denied = await client.call_tool("save_checkpoint", {"checkpoint_spec":checkpoint})
                assert denied.is_error and _decode(denied)["error"]["code"] == "approval_required"
                saved = checkpoints.save_checkpoint(session, CheckpointSpec(**checkpoint))
                assert saved["task"]["run_ids"] == [run_id]
                delta = _decode(await client.call_tool("get_context", refresh))["data"]
                assert delta["kind"] == "delta" and delta["set"]["checkpoint"]["id"] == saved["id"]
                assert "current_runs" not in delta.get("rows", {})
                assert "evidence" not in str(denied.structured_content)
                assert saved["task"]["evidence"] == {}
                checkpoints.save_checkpoint(session, CheckpointSpec(
                    task="Clustering handoff", session_key="cluster", module_id=module_cluster))

        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                health = _decode(await client.call_tool("get_project_health", {"limit": 1}))
                assert health["ok"] and len(health["data"]["issues"]) == 1
                brief = _decode(await client.call_tool("get_handoff", {"session_key":"qc"}))
                assert brief["ok"] and brief["data"]["checkpoint"]["next_steps"] == ["Finish QC"]
                assert brief["data"]["focus"][0]["run_id"] == run_id
                replay = nodes_service.register_run(session, register["node_id"], spec)
                assert replay["replayed"]
                assert replay["run"]["id"] == run_id
                restored = _decode(await client.call_tool(
                    "get_checkpoint", {"session_key": "qc", "module_id": module_qc}
                ))
                assert restored["data"]["checkpoint"]["id"] == saved["id"]
                assert restored["data"]["task"]["next_steps"] == ["Finish QC"]
                assert restored["data"]["runs"][0]["usable"] is False
                wrong_scope = _decode(await client.call_tool(
                    "get_checkpoint", {"session_key": "cluster", "module_id": module_qc}
                ))
                assert wrong_scope["error"]["code"] == "not_found"
                finish = {
                    "run_id": run_id,
                    "finish_spec": {"exit_code": 0, "idempotency_key": "qc-finish-e2e"},
                }
                assert (await client.call_tool("finish_analysis", finish)).is_error
                finish_spec = FinishSpec(**finish["finish_spec"])
                finished = mcp_tools._run_receipt(nodes_service.finish_run(session, run_id, finish_spec))
                assert finished["run"]["execution_status"] == "succeeded"
                assert finished["run"]["exit_code"] == 0
                assert "env" not in finished["run"]
                full = nodes_service.finish_run(session, run_id, finish_spec)
                assert full["replayed"]
                assert full["run"]["evidence"]["exit_code"] == 0
                result = _decode(await client.call_tool(
                    "get_context",
                    {"query": "QC retry", "module_id": module_qc, "review_status": "exploratory"},
                ))
                assert [run["run_id"] for run in result["data"]["current_runs"]] == [run_id]
                assert result["data"]["checkpoint"]["id"] == saved["id"]
                unmatched = _decode(await client.call_tool("get_context", {"query": "absent-e2e"}))
                assert unmatched["data"]["current_runs"] == []

    asyncio.run(asyncio.wait_for(scenario(), timeout=120))


def _decode(result) -> dict:
    structured = getattr(result, "structuredContent", None)
    if structured and isinstance(structured, dict):
        if set(structured) == {"result"}:
            return structured["result"]
        return structured
    for block in getattr(result, "content", []):
        text = getattr(block, "text", None)
        if text:
            return json.loads(text)
    raise AssertionError("no decodable MCP payload")
