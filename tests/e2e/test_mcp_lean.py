import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bioflow.core.ids import canonical_json
from bioflow.mcp.server import build_server
from tests.integration.test_task_memory import save


def test_wire_contract_all_modes(session, qc_chain):
    save(session, run_ids=[qc_chain["qc"]])

    async def run():
        default = build_server(session.root)
        lean = build_server(session.root, lean=True)
        assert len(await lean.list_tools()) == 34
        assert all(t.output_schema is None for t in await lean.list_tools())
        for name, args in [
            ("get_dashboard", {}),
            ("get_project_status", {}),
            ("get_context", {"detail": "auto"}),
            ("resume_session", {"session_key": "daily", "detail": "memory"}),
            ("get_checkpoint", {"session_key": "daily"}),
            ("inspect_node", {"run_id": "missing"}),
        ]:
            standard = await default.call_tool(name, args)
            data = standard.structured_content
            assert standard.content[0].text == canonical_json(data)
            result = await lean.call_tool(name, args)
            assert result.structured_content is None
            small = json.loads(result.content[0].text)
            if not data["ok"]:
                assert small == data
                continue
            assert "warnings" not in small
            assert small["data"].get("warnings", []) == data["warnings"]
            if name == "get_checkpoint":
                assert (
                    "task" not in small["data"]
                    and small["data"]["checkpoint"]["task"] == data["data"]["task"]
                )
            else:
                assert small["data"] == data["data"]
        assert len(await build_server(session.root, agent=True, lean=True).list_tools()) == 4

    asyncio.run(run())


def test_stdio_memory_text_only(session, qc_chain):
    save(session, run_ids=[qc_chain["qc"]])
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "bioflow.cli.main",
            "--project",
            str(session.root),
            "mcp",
            "--lean",
            "--context-only",
        ],
        env={**os.environ, "PYTHONPATH": str(Path.cwd() / "src")},
    )

    async def run():
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            assert len((await client.list_tools()).tools) == 5
            args = dict(session_key="daily", detail="memory", since="start")
            first = await client.call_tool("resume_session", args)
            assert first.structured_content is None
            result = json.loads(first.content[0].text)
            assert not first.is_error and result.get("ok"), result
            base = result["data"]
            assert base["context"]["status"] == "unconfirmed"
            args["since"] = base["token"]
            again = await client.call_tool("resume_session", args)
            assert json.loads(again.content[0].text)["data"]["kind"] == "unchanged"

    asyncio.run(run())
