"""Offline Codex app-server check in a fresh temporary project on Linux.

Requires the Codex binary and a BioFlow CLI with MCP installed. Uses two
ephemeral clients and synthetic counters. Does not start a model turn.
"""

import argparse
import json
import os
import signal
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path


def verify_resume(call, checkpoint_id, total):
    args = dict(session_key="acceptance", detail="memory")
    snap = call("resume_session", **args, since="start")
    current = snap["context"]
    if current["checkpoint_id"] != checkpoint_id or current["next_steps"] != ["verify"]:
        raise ValueError("checkpoint handoff failed")
    if call("resume_session", **args, since=snap["token"])["kind"] != "unchanged":
        raise ValueError("snapshot changed")
    if call("resume_session", session_key="acceptance", detail="usage")["total_tokens"] != total:
        raise ValueError("usage mismatch")


def timeout(*_):
    raise TimeoutError("Codex request timed out")


def host(codex, cli, project, total, checkpoint=None):
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder) / "client"
        home.mkdir()
        flags = ["--context-only", "--lean"] if checkpoint else []
        args = ["--project", str(project), "mcp", *flags]
        (home / "config.toml").write_text(
            f"""model_provider = "offline"
model = "local"
approval_policy = "never"
sandbox_mode = "read-only"
check_for_update_on_startup = false
[model_providers.offline]
name = "offline"
base_url = "http://127.0.0.1:1/v1"
wire_api = "responses"
[features]
apps = false
[analytics]
enabled = false
[feedback]
enabled = false
[mcp_servers.bioflow]
command = {json.dumps(str(cli), ensure_ascii=False)}
args = {json.dumps(args, ensure_ascii=False)}
startup_timeout_sec = 60
""",
            encoding="utf-8",
        )
        with app_server(codex, home, folder) as (req, _):
            tid = req(
                "thread/start",
                {
                    "cwd": folder,
                    "ephemeral": True,
                    "approvalPolicy": "never",
                    "sandbox": "read-only",
                },
            )["thread"]["id"]
            resp = req("mcpServerStatus/list", {"threadId": tid, "serverName": "bioflow"})
            catalog = resp["data"][0]["tools"]
            if not {"get_context", "resume_session"} <= catalog.keys() or (
                "save_checkpoint" in catalog
            ) != (checkpoint is None):
                raise RuntimeError("unexpected MCP access")

            def call(tool, **arguments):
                response = req(
                    "mcpServer/tool/call",
                    dict(threadId=tid, server="bioflow", tool=tool, arguments=arguments),
                )
                result = json.loads(response["content"][0]["text"])
                if not result.get("ok"):
                    raise RuntimeError(f"{tool}: {result.get('error')}")
                return result["data"]

            summary = call("get_context", detail="auto", session_key="acceptance")
            if not checkpoint:
                checkpoint = call(
                    "save_checkpoint",
                    checkpoint_spec={
                        "session_key": "acceptance",
                        "task": "synthetic host probe",
                        "next_steps": ["verify"],
                    },
                )["id"]
            verify_resume(call, checkpoint, total)
            return checkpoint, dict(tools=len(catalog), auto=summary["selected_detail"])


@contextmanager
def app_server(codex, home, cwd, on_event=None):
    env = {
        k: v for k, v in os.environ.items() if k in {"PATH", "LANG", "LC_ALL", "USER", "LOGNAME"}
    }
    env.update(HOME=str(home.parent), CODEX_HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.Popen(
        [codex, "app-server", "--listen", "stdio://"],
        env=env,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    serial = 0

    completed = []

    def notify(message):
        if on_event:
            on_event(message)
        if message.get("method") == "turn/completed":
            completed.append(message["params"]["turn"])

    def wait_turn():
        signal.alarm(90)
        while not completed:
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError("Codex stopped during a turn")
            notify(json.loads(line))
        signal.alarm(0)
        turn = completed.pop(0)
        if turn["status"] != "completed":
            raise RuntimeError(f"turn failed: {turn.get('error')}")

    def req(method, params=None):
        nonlocal serial
        serial += 1
        msg = {"jsonrpc": "2.0", "method": method}
        if method != "initialized":
            msg["id"] = serial
        if params is not None:
            msg["params"] = params
        signal.alarm(90)
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()
        if method == "initialized":
            signal.alarm(0)
            return None
        for line in proc.stdout:
            response = json.loads(line)
            if "method" in response or response.get("id") != serial:
                notify(response)
                continue
            signal.alarm(0)
            if "error" in response:
                raise RuntimeError(f"{method}: {response['error']}")
            return response["result"]
        raise RuntimeError("Codex stopped before replying")

    previous = signal.signal(signal.SIGALRM, timeout)
    try:
        req(
            "initialize",
            {
                "clientInfo": {"name": "bioflow_acceptance", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        req("initialized")
        yield req, wait_turn
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
        proc.stdin.close()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=8)
        proc.stdout.close()


def check(codex, cli):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def run(*args, data=None):
            output = subprocess.run(
                [cli, "--project", root, "--json", *args],
                input=data,
                stdout=subprocess.PIPE,
                text=True,
                check=True,
                timeout=60,
            )
            return json.loads(output.stdout)["data"]

        run("init")
        counters = dict(
            inputTokens=30,
            outputTokens=12,
            totalTokens=42,
            cachedInputTokens=8,
            reasoningOutputTokens=1,
        )
        msg = dict(
            method="thread/tokenUsage/updated",
            params=dict(threadId="synthetic", tokenUsage=dict(total=counters)),
        )
        result = run(
            "hook", "--session-key", "acceptance", "--stream", data=(json.dumps(msg) + "\n") * 2
        )
        if result != {"recorded": 1, "duplicates": 1, "ignored": 0}:
            raise ValueError("usage replay failed")
        checkpoint, full = host(codex, cli, root, 42)
        _, lean = host(codex, cli, root, 42, checkpoint)
        return dict(
            full=full, lean=lean, checkpoint_restored=True, unchanged=True, synthetic_hook=result
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True, help="Path to the Codex binary")
    parser.add_argument("--bioflow", type=Path, required=True, help="Path to the BioFlow CLI")
    opts = parser.parse_args()
    print(json.dumps(check(opts.codex.absolute(), opts.bioflow.absolute())))
