"""Real Codex hook lifecycle against a loopback-only, fixed Responses fixture.

No API keys, inference, existing Codex configuration or project data are used.
Only the two exact command hashes generated in the temporary home are trusted.
"""

import argparse
import json
import shlex
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if __package__:
    from .codex_acceptance import app_server
else:
    from codex_acceptance import app_server


def trust_config(entries, path, command):
    if len(entries) != 2 or {e["eventName"] for e in entries} != {
        "sessionStart",
        "postModelRequest",
    }:
        raise ValueError("expected two isolated hooks")
    config = ""
    for e in entries:
        if (
            not e["enabled"]
            or e["sourcePath"] != str(path)
            or e["command"] != command
            or e["handlerType"] != "command"
            or e["trustStatus"] != "untrusted"
        ):
            raise ValueError("unexpected hook in isolated home")
        config += f"\n[hooks.state.{json.dumps(e['key'], ensure_ascii=False)}]\ntrusted_hash = {json.dumps(e['currentHash'])}\n"
    return config


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses" or self.headers.get("Authorization"):
            self.send_error(400)
            return
        body = self.rfile.read(int(self.headers["content-length"]))
        self.server.markers.append(self.server.expected.encode() in body)
        n = len(self.server.markers)
        item = dict(
            type="message",
            id=f"msg_{n}",
            role="assistant",
            content=[dict(type="output_text", text="fixture-ok")],
        )
        usage = dict(
            input_tokens=130,
            output_tokens=17,
            total_tokens=147,
            input_tokens_details={"cached_tokens": 20},
            output_tokens_details={"reasoning_tokens": 5},
        )
        events = [
            dict(type="response.created", response=dict(id=f"resp_{n}")),
            dict(type="response.output_item.added", item=dict(item, content=[])),
            dict(type="response.output_text.delta", delta="fixture-ok"),
            dict(type="response.output_item.done", item=item),
            dict(
                type="response.completed",
                response=dict(id=f"resp_{n}", usage=usage, output=[item], status="completed"),
            ),
        ]
        content = "".join("data: " + json.dumps(r) + "\n\n" for r in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def exercise(codex, cli, folder, server):
    root = folder / "project with spaces"
    home = folder / "client"
    root.mkdir()
    home.mkdir()
    key = "acceptance"

    def run(*args, data=None):
        return json.loads(
            subprocess.check_output(
                [cli, "--project", root, "--json", *args],
                input=json.dumps(data) if data else "",
                text=True,
                timeout=60,
            )
        )

    run("init")
    config = home / "config.toml"
    config.write_text(f"""model_provider = "offline"
model = "gpt-5.4"
approval_policy = "never"
sandbox_mode = "read-only"
check_for_update_on_startup = false
[model_providers.offline]
name = "offline"
base_url = "http://127.0.0.1:{server.server_port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
[features]
apps = false
hooks = true
[analytics]
enabled = false
[feedback]
enabled = false
""")
    hookfile = home / "hooks.json"
    hookfile.write_text(json.dumps(run("codex-hook", "--session-key", key, "--print-config")))
    command = shlex.join([str(cli), "--project", str(root), "codex-hook", "--session-key", key])

    def catalog(req):
        entry = req("hooks/list", dict(cwds=[str(root)]))["data"][0]
        if entry["errors"]:
            raise RuntimeError(entry["errors"])
        return entry["hooks"]

    with app_server(codex, home, root) as (req, _):
        extra = trust_config(catalog(req), hookfile, command)
    config.write_text(config.read_text() + extra)

    def save(label):
        spec = dict(
            session_key=key, task="handoff", next_steps=[f"verify-{label}"], open_errors=["review"]
        )
        server.expected = run("checkpoint", "save", "--spec", "-", data=spec)["data"]["id"]

    hooks = []

    def observe(msg):
        if msg.get("method") == "hook/completed":
            event = msg["params"]["run"]
            if event["status"] != "completed":
                raise RuntimeError(f"failed hook: {event['eventName']}")
            hooks.append(event["eventName"])

    server.markers = []
    prior = None
    for label in ("startup", "resume", "new_thread"):
        save(label)
        with app_server(codex, home, root, observe) as (req, wait_turn):
            entries = catalog(req)
            if len(entries) != 2 or any(e["trustStatus"] != "trusted" for e in entries):
                raise RuntimeError("temporary hook trust missing")
            if label == "resume":
                tid = req("thread/resume", dict(threadId=prior, cwd=str(root)))["thread"]["id"]
            else:
                tid = req("thread/start", dict(cwd=str(root), ephemeral=False))["thread"]["id"]
            if (tid == prior) != (label == "resume"):
                raise RuntimeError("unexpected thread identity")
            prior = tid

            def turn(thread_id):
                req(
                    "turn/start",
                    dict(threadId=thread_id, input=[dict(type="text", text="synthetic")]),
                )
                wait_turn()

            turn(tid)
            if label == "startup":
                req("thread/compact/start", dict(threadId=tid))
                wait_turn()
                save("after_compaction")
                turn(tid)
    usage = run("tokens", "--session-key", key)["data"]
    if (
        server.markers != [True] * 5
        or hooks.count("sessionStart") != 4
        or hooks.count("postModelRequest") != 5
        or usage["requests"] != 5
        or usage["total_tokens"] != 735
        or usage["uncached_input_tokens"] != 550
    ):
        raise RuntimeError(f"hook delivery mismatch: {server.markers}, {hooks}, {usage}")
    return dict(
        hooks=hooks,
        checkpoint_in_requests=server.markers,
        requests=usage["requests"],
        synthetic_tokens=usage["total_tokens"],
        compaction=True,
        resume=True,
        fresh_thread=True,
    )


def check(codex, cli, parent=None):
    with (
        tempfile.TemporaryDirectory(dir=parent) as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server,
    ):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            return exercise(codex, cli, Path(tmp).resolve(), server)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--bioflow", type=Path, required=True)
    parser.add_argument("--parent", type=Path)
    opts = parser.parse_args()
    print(json.dumps(check(opts.codex.absolute(), opts.bioflow.absolute(), opts.parent)))
