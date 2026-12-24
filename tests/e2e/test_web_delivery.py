"""Run the optional delivery exercise with an offline wheel and a local Firefox."""

import json
import os
import select
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from bioflow import SCHEMA_VERSION, __version__
from bioflow.core.models import ClaimSpec
from bioflow.services import claims
from tests.e2e.test_web import fetch, local_server  # noqa: F401
from tests.e2e.web_tabs import check_tabs
from tests.integration.test_claim_impact import link


def test_web_compatibility(local_server):  # noqa: F811
    code, raw = fetch(local_server)
    assert code == 200
    status = json.loads(raw)
    assert status["schema_version"] == SCHEMA_VERSION
    assert status["web_api"] == 1 and status["version"] == __version__
    code, js = fetch(local_server, "/app.js")
    assert code == 200 and b"web_api" in js
    assert json.loads(fetch(local_server, "/api/changes")[1])["web_api"] == 1


def project_snapshot(root):
    # Only tiny synthetic test files. SQLite may allocate transient WAL sidecars.
    return {
        str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file() and not p.name.endswith(("-shm", "-wal"))
    }


@pytest.mark.skipif(not os.getenv("BIOFLOW_TEST_WHEEL"), reason="requires staged offline wheel")
def test_installed_web(tmp_path, project_root, qc_chain, session):
    claim = claims.register(
        session, ClaimSpec(text="synthetic source", links=[link(session, qc_chain["deg"])])
    )
    session.close()
    before = project_snapshot(project_root)
    assert ".bioflow/state.sqlite" in before
    assert not list(project_root.rglob("*-wal"))
    site = tmp_path / "installed"
    env = dict(os.environ, HOME=str(tmp_path), PIP_NO_INDEX="1", PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-index",
            "--no-deps",
            "--no-compile",
            "--target",
            str(site),
            os.environ["BIOFLOW_TEST_WHEEL"],
        ],
        cwd=tmp_path,
        env=env,
        check=True,
    )
    env["PYTHONPATH"] = str(site)
    check = subprocess.check_output(
        [sys.executable, "-c", "import bioflow; print(bioflow.__file__)"], cwd=tmp_path, env=env
    )
    assert Path(check.decode().strip()).is_relative_to(site)
    cli = str(site / "bin" / "bioflow")
    trace = tmp_path / "copy.json"
    trace.write_bytes(subprocess.check_output(
        [cli, "claim", "export", claim["id"]], cwd=project_root, env=env
    ))
    check = subprocess.check_output(
        [cli, "--json", "claim", "verify", str(trace)], cwd=tmp_path, env=env
    )
    report = json.loads(check)["data"]
    assert report["verified"] and report["steps"] == 4
    assert report["omissions"] and not report["recomputable"]
    html = subprocess.check_output(
        [cli, "dashboard", "--format", "html"], cwd=project_root, env=env
    )
    assert b"<html" in html.lower() and b"cdn." not in html
    removed = subprocess.run(
        [cli, "graph", "--format", "html"], cwd=project_root, env=env, capture_output=True
    )
    assert removed.returncode != 0 and b"bioflow web" in removed.stdout + removed.stderr
    with subprocess.Popen(
        [cli, "--json", "web", "--port", "0"],
        cwd=project_root,
        env=env,
        stdout=subprocess.PIPE,
    ) as proc:
        try:
            assert select.select([proc.stdout], [], [], 12)[0]
            url = json.loads(proc.stdout.readline())["url"]
            assert url.startswith("http://127.0.0.1:")
            check_tabs(url)
            proc.send_signal(signal.SIGINT)
            assert proc.wait(8) == 0
        finally:
            if proc.poll() is None:
                proc.terminate()
    assert project_snapshot(project_root) == before
    assert not any(p.stat().st_size for p in project_root.rglob("*-wal"))


@pytest.mark.skipif(not os.getenv("BIOFLOW_TEST_GECKODRIVER"), reason="requires Firefox")
def test_expired_event_cursor_renews_overview(local_server):  # noqa: F811
    import time

    def exercise(req, url):
        def js(expression):
            return req("/execute/sync", {"script": "return " + expression, "args": []})

        def wait(expression):
            until = time.monotonic() + 8
            while time.monotonic() < until:
                if js(expression):
                    return
                time.sleep(0.08)
            pytest.fail(expression)

        req("/url", {"url": url})
        shown = "document.getElementById('observed').innerText.startsWith('修订 ')"
        wait(shown)
        js("""(window.originalFetch=window.fetch,window.fetch=(...args)=>{
            if(args[0].startsWith('/api/events')){
                window.fetch=originalFetch;
                args[0]='/api/events?cursor=999999_expired';
            }
            return originalFetch(...args);
        },true)""")
        wait("document.getElementById('sequence').innerText.includes('游标已失效')")
        wait(shown)

    check_tabs(local_server.origin, exercise_tabs=exercise)


@pytest.mark.skipif(not os.getenv("BIOFLOW_TEST_GECKODRIVER"), reason="requires Firefox")
def test_resync_bypasses_old_observation(local_server, session):  # noqa: F811
    """A hung old generation may neither stall replay nor overwrite its replacement."""
    import time

    from tests.integration.test_rc2_scope import output
    from tests.integration.test_rc3_proof import rewrite

    output(session)
    original = session.repo.conn.serialize()

    def exercise(req, url):
        def js(expression):
            return req("/execute/sync", {"script": "return " + expression, "args": []})

        def wait(expr):
            until = time.monotonic() + 6
            while time.monotonic() < until:
                if js(expr):
                    return
                time.sleep(0.08)
            pytest.fail(expr)

        req("/url", {"url": url})
        row = "document.querySelector('#runs tr td:last-child')"
        wait(f"{row}?.innerText === '通过'")
        js("""(window.orig=window.fetch,window.fetch=async (...args)=>{
          if(args[0].startsWith('/api/changes') && !window.held){
            window.held=true;
            const old=await orig('/api/changes');
            return new Promise(resolve=>{window.releaseOld=()=>resolve(old)});
          }
          if(args[0].startsWith('/api/events') && window.expire){
            window.expire=false;
            args[0]='/api/events?cursor=999999_expired';
          }
          return orig(...args);
        },true)""")
        wait("!!window.releaseOld")
        rewrite(session.root / "1.数据质控/a.tsv", "same")
        js("(window.expire=true)")
        wait("document.getElementById('sequence').innerText.includes('游标已失效')")
        shown = "document.getElementById('observed').innerText.startsWith('修订 ')"
        wait(f"{shown} && {row}.innerText === '待复核'")
        js("(window.releaseOld(),true)")
        time.sleep(0.4)
        assert js(f"{shown} && {row}.innerText === '待复核'")

    check_tabs(local_server.origin, exercise_tabs=exercise)
    assert session.repo.conn.serialize() == original
