"""Only loopback traffic and disposable synthetic projects are used here."""

import json
import socket
import sqlite3
from http.client import HTTPConnection
from threading import Thread

import pytest

from bioflow.core.errors import BioFlowError
from bioflow.web.server import open_server


@pytest.fixture
def local_server(project_root):
    with open_server(project_root, 0) as server:
        assert server.server_address[0] == "127.0.0.1"
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(3)
            assert not worker.is_alive()
    with pytest.raises(OSError):
        socket.create_connection(server.server_address, timeout=1)


def fetch(server, path="/api/status", method="GET", **headers):
    conn = HTTPConnection(*server.server_address, timeout=5)
    try:
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        assert response.getheader("Access-Control-Allow-Origin") is None
        assert response.getheader("Cache-Control") == "no-store"
        return response.status, response.read()
    finally:
        conn.close()


def test_read_only_and_conflict(local_server, project_root, cli_env):
    db = project_root / ".bioflow/state.sqlite"
    before = db.read_bytes()
    status, body = fetch(local_server)
    assert status == 200 and json.loads(body)["read_only"]
    assert str(project_root).encode() not in body
    assert fetch(local_server, Origin=local_server.origin)[0] == 200
    assert cli_env("web", "--port", str(local_server.server_port)).exit_code != 0
    assert db.read_bytes() == before
    assert cli_env("--json", "status").exit_code == 0


@pytest.mark.parametrize(
    "path",
    [
        "/../bioflow.yaml",
        "/.bioflow/state.sqlite",
        "/%2e%2e/a",
        "/api/status?project=/tmp",
        "//api/status",
        "/api/status#x",
    ],
)
def test_route_allowlist(local_server, path):
    assert fetch(local_server, path)[0] in (400, 404)


@pytest.mark.parametrize("method", ["POST", "PATCH", "PUT", "DELETE", "OPTIONS", "TRACE"])
def test_no_write_methods(local_server, method):
    assert fetch(local_server, method=method)[0] == 405


def test_host_and_origin(local_server):
    for headers in (
        {"Host": "other.invalid"},
        {"Origin": "null"},
        {"Origin": "http://example.invalid"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        assert fetch(local_server, **headers)[0] == 403


def test_missing_or_old_db_not_migrated(project_root, tmp_path):
    with pytest.raises(BioFlowError):
        open_server(tmp_path, 0)
    db = project_root / ".bioflow/state.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version=3")
    conn.commit()
    conn.close()
    before = db.read_bytes()
    with pytest.raises(BioFlowError, match="版本"):
        open_server(project_root, 0)
    assert db.read_bytes() == before


def test_replaced_database_fails_closed(local_server, project_root):
    db = project_root / ".bioflow/state.sqlite"
    old = db.rename(db.with_suffix(".old"))
    db.write_bytes(old.read_bytes())
    status, body = fetch(local_server)
    assert status == 503 and str(project_root).encode() not in body


def test_cli_starts_and_stops_without_optional_packages(project_root):
    import os
    import select
    import signal
    import subprocess
    import sys

    env = dict(os.environ)
    command = [
        sys.executable,
        "-B",
        "-c",
        """
import sys
sys.modules.update({name: None for name in ("fastapi","starlette","uvicorn")})
from bioflow.cli.main import main
assert "bioflow.web.server" not in sys.modules
main()
""",
        "--json",
    ]
    result = subprocess.run(
        [*command, "status"], cwd=project_root, env=env, check=True, capture_output=True
    )
    assert json.loads(result.stdout)["ok"]
    with subprocess.Popen(
        [*command, "web", "--port", "0"],
        cwd=project_root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as proc:
        try:
            assert select.select([proc.stdout], [], [], 10)[0]
            url = json.loads(proc.stdout.readline())["url"]
            assert url.startswith("http://127.0.0.1:")
            conn = HTTPConnection("127.0.0.1", int(url.rsplit(":", 1)[1]), timeout=3)
            conn.request("GET", "/api/status")
            assert conn.getresponse().status == 200
            conn.close()
            proc.send_signal(signal.SIGINT)
            assert proc.wait(5) == 0
        finally:
            if proc.poll() is None:
                proc.terminate()


def test_new_project_and_asset_scope(local_server):
    status, raw = fetch(local_server, "/api/overview")
    assert status == 200 and json.loads(raw)["state"] == "new_project"
    status, html = fetch(local_server, "/")
    assert status == 200 and "项目总览" in html.decode()
    for asset in ("/app.js", "/app.css"):
        code, body = fetch(local_server, asset)
        assert code == 200 and b"https://" not in body and b"innerHTML" not in body
    assert fetch(local_server, "/server.py")[0] == 404


def test_overview_matches_cli(local_server, session, cli_env):
    from bioflow.services import branches
    from tests.conftest import make_node, make_run
    from tests.e2e.test_dependency_versions import call

    def overview():
        code, raw = fetch(local_server, "/api/overview")
        assert code == 200
        return json.loads(raw)

    assert overview()["state"] == "no_runs"
    rid = make_run(session, make_node(session, "1.数据质控", "QC"), outputs=["1.数据质控/qc.tsv"])
    branches.create_branch(session, name="adopted", tips=[rid])
    branches.accept_branch(session, "adopted")
    view = overview()
    cli = call(cli_env, "dashboard")
    assert view["counts"] == cli["counts"] and view["project"] == cli["project"]
    assert view["state"] == "ready" and view["health"]["total"] == cli["health"]["total"] == 0
    assert view["observed_at"] and view["accepted"] == ["adopted"]
    assert view["blocked"] == 0 and view["needs_review"] == 0
    (session.root / "1.数据质控/qc.tsv").rename(session.root / "missing")
    assert overview()["needs_review"] == 1


def test_failed_check_never_looks_clean(local_server, monkeypatch):
    from bioflow.services import overview

    def failed(*args, **kwargs):
        raise OSError("private failure")

    monkeypatch.setattr(overview, "dashboard", failed)
    code, body = fetch(local_server, "/api/overview")
    assert code == 503 and b"private" not in body and b"total" not in body


def poll(server, cursor=""):
    code, body = fetch(server, "/api/changes" + ("?cursor=" + cursor if cursor else ""))
    assert code == 200, body
    return json.loads(body)


def test_no_revision_event_and_replay(local_server, session, monkeypatch):
    from bioflow.services import discovery

    start = poll(local_server)
    assert start["kind"] == "snapshot" and "overview" in start
    monkeypatch.setattr(discovery, "_inventory", lambda *a, **kw: pytest.fail("idle rescan"))
    assert poll(local_server, start["cursor"])["kind"] == "unchanged"
    with session.write(bump_revision=False) as tx:
        session.event(tx, "external_observation", payload={"private": "hidden"})
    change = poll(local_server, start["cursor"])
    assert change["revision"] == start["revision"]
    assert change["event_seq"] > start["event_seq"]
    assert change["file_batch"] == start["file_batch"]
    assert "hidden" not in str(change) and "overview" not in change
    assert [e["action"] for e in change["events"]] == ["external_observation"]
    assert poll(local_server, start["cursor"])["events"] == change["events"]
    assert poll(local_server, change["cursor"])["events"] == []


def test_changed_file_and_second_tab(local_server, session):
    from tests.conftest import make_node, make_run

    path = "1.数据质控/result.tsv"
    start = poll(local_server)
    make_run(session, make_node(session, "1.数据质控", "run"), outputs=[path])
    added = poll(local_server, start["cursor"])
    assert added["overview"]["counts"]["runs"] == 1
    assert added["revision"] > start["revision"]
    assert added["observation"]["mode"] == "local"
    assert "Database" in added["observation"]["excluded"]
    replacement = session.root / "new.tsv"
    replacement.write_text("changed externally")
    replacement.replace(session.root / path)
    changed = poll(local_server, added["cursor"])
    again = poll(local_server, added["cursor"])
    assert changed["revision"] == added["revision"] and changed["events"] == []
    assert (
        changed["file_batch"] > added["file_batch"] and again["file_batch"] == changed["file_batch"]
    )
    assert changed["overview"]["needs_review"] == 1 and again["overview"] == changed["overview"]
    assert poll(local_server, "expired")["kind"] == "snapshot"


def test_manual_watch_fallback(local_server, session, monkeypatch):
    from bioflow.services import inventory_watch

    monkeypatch.setattr(inventory_watch, "_open", lambda: -1)
    state = poll(local_server)
    assert state["observation"]["mode"] == "manual"
    assert poll(local_server, state["cursor"])["kind"] == "unchanged"
    assert poll(local_server)["file_batch"] > state["file_batch"]


def test_trace_branch_and_focus(local_server, session, qc_chain, monkeypatch):
    from bioflow.services import branches
    from bioflow.storage.repositories import Repository

    chain = qc_chain
    branch = branches.create_branch(
        session, name="共有上游", tips=[chain["annotation"], chain["deg"]]
    )["branch"]
    monkeypatch.setattr(Repository, "dependency_edges", lambda *_: pytest.fail("full graph"))
    base = "/api/trace?branch=" + branch["id"] + "&module=" + branch["module_id"]
    code, raw = fetch(local_server, base)
    assert code == 200
    data = json.loads(raw)
    assert data["branches"][0]["name"] == "共有上游" and data["modules"]
    ids = [r["run_id"] for r in data["nodes"]]
    assert len(ids) == len(set(ids)) == 4 and chain["qc"] not in ids
    assert len(data["edges"]) == 3
    assert [n["run_id"] for n in data["nodes"] if n["shared"]] == [chain["cluster"]]
    code, raw = fetch(local_server, base + "&q=harmony")
    assert [n["run_id"] for n in json.loads(raw)["nodes"]] == [chain["harmony"]]
    path = "/api/trace?run=" + chain["cluster"]
    code, raw = fetch(local_server, path)
    detail = json.loads(raw)
    assert len(detail["nodes"]) == 4 and len(detail["edges"]) == 3
    assert detail["params"] == {"resolution": 0.8}
    assert detail["files"][0]["relpath"].endswith(".rds")
    assert detail["jobs"] == [] and "progress" not in detail and "reasons" in detail
    from bioflow.core.models import ExternalJobObservationSpec
    from bioflow.services.external_jobs import record_job_observation

    record_job_observation(
        session,
        chain["cluster"],
        ExternalJobObservationSpec(scheduler="local", job_id="X1", status="PENDING"),
    )
    job = json.loads(fetch(local_server, path)[1])["jobs"][0]
    assert job["status"] == "PENDING" and job["observed_at"] and "progress" not in job


def test_trace_bounded_search_and_parameters(local_server, session, monkeypatch):
    from bioflow.storage.repositories import Repository
    from tests.conftest import make_node, make_run

    node = make_node(session, "1.数据质控", "record")
    first = make_run(session, node, params={"nested": {"token": "secret-value", "size": 4}})
    for _ in range(26):
        make_run(session, node, inputs=[first])
    original = Repository.graph_nodes

    def bounded(self, *, ids, **kwargs):
        assert len(ids) <= 25
        return original(self, ids=ids, **kwargs)

    monkeypatch.setattr(Repository, "graph_nodes", bounded)
    initial = json.loads(fetch(local_server, "/api/trace")[1])
    assert initial["more"] and len(initial["nodes"]) == 25
    assert len(json.loads(fetch(local_server, "/api/trace?offset=25")[1])["nodes"]) == 2
    located = json.loads(fetch(local_server, "/api/trace?q=" + first)[1])
    assert located["nodes"][0]["run_id"] == first
    detail = json.loads(fetch(local_server, "/api/trace?run=" + first)[1])
    assert detail["more"] and len(detail["nodes"]) <= 25
    assert "secret-value" not in str(detail) and detail["params"]["nested"]["size"] == 4
    for arg in ["project=other", "q=x&q=y", "offset=-1", "run=../", "run=" + first + "&q=xyz"]:
        assert fetch(local_server, "/api/trace?" + arg)[0] == 400
