import asyncio
import json
import os
import sys

import jsonschema
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bioflow.core.ids import canonical_json
from bioflow.core.models import CheckpointSpec
from bioflow.mcp.server import build_server
from bioflow.services import checkpoints, context


def test_catalog_is_compact_and_keeps_constraints(project_root):
    server = build_server(project_root)
    tools = asyncio.run(server.list_tools())
    catalog = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools]
    assert len(catalog) == 34 and len(canonical_json(catalog)) < 18000
    schemas = {t["name"]: t["inputSchema"] for t in catalog}
    for schema in schemas.values():
        jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate({"since": None, "top_k": 3}, schemas["get_context"])
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"top_k": "3"}, schemas["get_context"])
    assert "additionalProperties" in str(schemas["save_checkpoint"])
    assert schemas["invalidate_node"]["required"] == ["approved_plan_token"]


def test_context_only_reuses_checkpoint_across_stdio_processes(session, qc_chain):
    def params(*flags):
        return StdioServerParameters(
            command=sys.executable,
            args=["-m", "bioflow.cli.main", "--project", str(session.root), "mcp", *flags],
            env=dict(os.environ),
        )

    async def call(c, name, args):
        result = await c.call_tool(name, args)
        return json.loads(result.content[0].text)["data"]

    async def scenario():
        scope = {"session_key": "daily", "query": "QC"}
        async with stdio_client(params()) as streams, ClientSession(*streams) as c:
            await c.initialize()
            first = await call(c, "get_context", {**scope, "since": "start"})
            spec = {"task": "follow up", "session_key": "daily"}
            denied = await c.call_tool("save_checkpoint", {"checkpoint_spec": spec, "context_token": first["token"]})
            assert denied.is_error and not denied.structured_content["ok"]
            local = context.get_context(session, **scope, detail="compact", since="start")
            assert first["token"] == local["token"]
            saved = checkpoints.save_checkpoint(session, CheckpointSpec(**spec), context_token=first["token"])
        async with stdio_client(params("--context-only")) as streams, ClientSession(*streams) as c:
            init = await c.initialize()
            tools = (await c.list_tools()).tools
            assert {t.name for t in tools} == {
                "get_context",
                "open_project",
                "get_handoff",
                "resume_session",
                "inspect_node",
            }
            assert (
                len(
                    canonical_json(
                        [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools]
                    )
                )
                + len(init.instructions)
                < 4000
            )
            assert (
                await c.call_tool("save_checkpoint", {"checkpoint_spec": {"task": "blocked"}})
            ).is_error
            diff = await call(c, "get_context", {**scope, "since": "checkpoint"})
            assert diff["kind"] == "delta" and diff["set"]["checkpoint"]["id"] == saved["id"]
            assert "rows" not in diff
            task = await call(
                c, "get_context", {"detail": "task", "session_key": "daily", "query": "QC"}
            )
            assert task["current_runs"] and "relevance" in task["current_runs"][0]
            auto = await call(c, "get_context", {"detail": "auto", "session_key": "daily"})
            assert auto["selected_detail"] == "task"

    asyncio.run(asyncio.wait_for(scenario(), timeout=60))


def test_context_only_exclusive(cli_env):
    assert cli_env("mcp", "--agent", "--context-only").exit_code == 2


def test_catalog_preserves_field_names_and_constrained_unions():
    from bioflow.mcp.server import _compact_schema

    fields = {
        "title": {"type": "string", "title": "Title"},
        "default": {"type": "string", "default": "hi"},
    }
    optional = {"anyOf": [{"type": "string", "minLength": 2}, {"type": "null"}]}
    result = _compact_schema({"properties": fields, "$defs": {"title": optional}})
    assert result["properties"] == {"title": {"type": "string"}, "default": fields["default"]}
    assert result["$defs"]["title"] == optional and "title" in fields["title"]
