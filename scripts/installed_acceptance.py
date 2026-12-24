"""Run with the clean candidate Python and an absolute previous CLI path."""

import argparse
import asyncio
import json
import os
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from http.client import HTTPConnection
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import bioflow


async def mcp_claims(cli, root):
    params = StdioServerParameters(
        command=str(cli),
        args=["--project", str(root), "mcp"],
        env={**os.environ, "BIOFLOW_MCP_READONLY": "1"},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        reply = await client.call_tool("get_file_impact", {"section": "claims"})
        assert not reply.is_error
        return reply.structured_content["data"]


def portable_web(root):
    with subprocess.Popen(
        [sys.executable, str(root / "BioFlow"), "--json", "web", "--port", "0"],
        cwd=root,
        stdout=subprocess.PIPE,
    ) as proc:
        try:
            assert select.select([proc.stdout], [], [], 15)[0]
            url = urlsplit(json.loads(proc.stdout.readline())["url"])
            assert url.hostname == "127.0.0.1"
            for path in ("/", "/app.js", "/dag.js", "/app.css", "/api/status", "/api/graph", "/api/claims"):
                with closing(HTTPConnection("127.0.0.1", url.port, timeout=10)) as connection:
                    connection.request("GET", path)
                    response = connection.getresponse()
                    raw = response.read()
                    assert response.status == 200 and raw
                    if path == "/api/status":
                        status = json.loads(raw)
                        assert status["version"] == bioflow.__version__ and status["read_only"]
            return json.loads(raw)
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=10)


def exercise(previous, parent):
    cli = Path(sys.executable).with_name("bioflow")
    root = parent / "synthetic"
    root.mkdir()
    assert Path(bioflow.__file__).is_relative_to(sys.prefix)
    assert version("bioflow") == bioflow.__version__

    def run(*args, tool=cli, project=root):
        result = subprocess.check_output(
            [tool, "--project", project, "--json", *args], cwd=parent, timeout=30
        )
        row = json.loads(result)
        assert row["ok"]
        return row

    original = run("init", "--workspace", tool=previous)
    saved = parent / "backup.sqlite"
    run("backup", "--to", saved)
    program = root / "BioFlow"
    manifest = (program / "MANIFEST.json").read_bytes()
    protected = root / "Database/RawData/protected.txt"
    protected.write_text("synthetic")

    def change(*command):
        preview = run("workspace", *command, "--dry-run")["data"]
        assert not preview.get("blocked") and not preview.get("up_to_date")
        plan = run("workspace", *command, "--prepare")["data"]
        result = run("plan", "apply", plan["id"], "--digest", plan["digest"])["data"]
        assert result["to_version"] == preview["to_version"]
        return plan["id"], result["to_version"]

    uid, new = change("upgrade")
    assert new == bioflow.__version__
    assert run("workspace", "upgrade", "--dry-run")["data"]["up_to_date"]
    page = run("claim", "show")["data"]
    assert asyncio.run(mcp_claims(cli, root)) == page == portable_web(root)
    _, old = change("rollback", uid)
    assert (program / "VERSION").read_text().strip() == old != new
    assert (program / "MANIFEST.json").read_bytes() == manifest
    assert protected.read_text() == "synthetic"
    rolled = run("status", tool=previous)
    assert rolled["project_id"] == original["project_id"]
    assert rolled["revision"] == original["revision"] + 4
    restored = parent / "restored"
    (restored / ".bioflow").mkdir(parents=True)
    shutil.copyfile(root / "bioflow.yaml", restored / "bioflow.yaml")
    db = restored / ".bioflow/state.sqlite"
    shutil.copyfile(saved, db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        assert con.execute("pragma integrity_check").fetchall() == [("ok",)]
        assert not con.execute("pragma foreign_key_check").fetchall()
    copy = run("status", project=restored)
    assert copy["project_id"] == original["project_id"] and copy["revision"] == original["revision"]
    print(
        json.dumps(
            dict(
                previous=old,
                candidate=new,
                readers=3,
                restored_revision=copy["revision"],
                rollback_revision=rolled["revision"],
            )
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    args = parser.parse_args()
    if not __debug__ or os.getenv("PYTHONPATH"):
        parser.error("use an isolated interpreter with assertions enabled and no PYTHONPATH")
    with TemporaryDirectory() as tmp:
        exercise(args.previous.resolve(), Path(tmp))
