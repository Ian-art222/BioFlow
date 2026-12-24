"""Loopback graph API. Only synthetic projects, never their raw files."""

import json
import os

import pytest

from bioflow.services import branches
from tests.conftest import make_node, make_run
from tests.e2e.test_web import fetch, local_server  # noqa: F401
from tests.e2e.web_tabs import check_tabs


def graph(server, previous=""):
    path = "/api/graph" + ("?since=" + previous if previous else "")
    status, payload = fetch(server, path)
    assert status == 200
    return json.loads(payload)


def test_full_graph_and_new_edge(local_server, session, qc_chain):  # noqa: F811
    branch = branches.create_branch(session, name="candidate", tips=[qc_chain["cluster"]])["branch"]
    for i in range(55):
        make_run(session, make_node(session, "1.数据质控", f"test-{i}"))
    revision = session.revision
    before = session.repo.conn.serialize()
    first = graph(local_server)
    assert len(first["nodes"]) == len(first["reuse"]) == 60
    assert first["revision"] == revision and len(first["edges"]) == 4
    assert first["branches"][0]["id"] == branch["id"]
    assert first["branches"][0]["tips"] == [qc_chain["cluster"]]
    assert graph(local_server, first["key"]).keys() == {"key", "revision", "file_batch", "reuse"}
    assert session.repo.conn.serialize() == before
    child = make_run(session, make_node(session, "1.数据质控", "new"), inputs=[qc_chain["cluster"]])
    second = graph(local_server, first["key"])
    ids = [r["run_id"] for r in second["nodes"]]
    assert second["revision"] > revision and len(ids) == 61
    assert [ids.index(qc_chain["cluster"]), ids.index(child)] in second["edges"]


def test_graph_drift_and_minimal_fields(local_server, session):  # noqa: F811
    label = "</script><span>用户输入 & A</span>"
    path = "1.数据质控/check.tsv"
    parent = make_run(
        session,
        make_node(session, "1.数据质控", label),
        outputs=[path],
        params={"password": "excluded-parameter"},
    )
    child = make_run(session, make_node(session, "1.数据质控", "child"), inputs=[parent])
    first = graph(local_server)
    ids = [r["run_id"] for r in first["nodes"]]
    assert first["nodes"][ids.index(parent)]["node"] == label
    assert path not in str(first) and "excluded-parameter" not in str(first)
    assert first["reuse"] == "11"
    f = session.root / path
    st = f.stat()
    f.write_bytes(b"X" * st.st_size)
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    second = graph(local_server, first["key"])
    assert second["file_batch"] > first["file_batch"]
    assert second["revision"] == first["revision"] and "edges" not in second
    assert second["reuse"][ids.index(child)] == second["reuse"][ids.index(parent)] == "0"


def test_graph_route(local_server, cli_env):  # noqa: F811
    assert graph(local_server)["nodes"] == []
    assert fetch(local_server, "/api/graph?project=other")[0] == 404
    assert fetch(local_server, "/api/graph", "POST")[0] == 405
    assert fetch(local_server, "/api/graph", Origin="null")[0] == 403
    code, asset = fetch(local_server, "/dag.js")
    assert code == 200 and b"innerHTML" not in asset and b"https://" not in asset
    assert cli_env("graph", "--format", "html").exit_code != 0


@pytest.mark.skipif(not os.getenv("BIOFLOW_TEST_GECKODRIVER"), reason="isolated browser required")
def test_live_dag_browser(local_server, session, qc_chain):  # noqa: F811
    import time

    branch = branches.create_branch(session, name="focus", tips=[qc_chain["cluster"]])["branch"]

    def exercise(req, url):
        req("/url", {"url": url})

        def js(expr):
            return req("/execute/sync", {"script": "return " + expr, "args": []})

        def wait(expr):
            for _ in range(180):
                if js(expr):
                    return
                time.sleep(0.1)
            raise AssertionError(expr)

        wait("document.querySelectorAll('#graph .vertex').length===5")
        assert js("document.querySelectorAll('#graph .edge').length") == 4
        js("document.querySelector('[data-run=\"" + qc_chain["cluster"] + "\"]').click()")
        wait("document.getElementById('detail').innerText.includes('resolution')")
        js("document.getElementById('upstream').click()")
        assert js("document.querySelectorAll('#graph .ancestor').length") == 2
        js("document.getElementById('downstream').click()")
        assert js("document.querySelectorAll('#graph .descendant').length") == 2
        before = js("document.getElementById('world').style.transform")
        rect = js("document.getElementById('graph').getBoundingClientRect().toJSON()")
        start = dict(
            type="pointerMove", duration=0, x=int(rect["left"]) + 10, y=int(rect["top"]) + 14
        )
        req(
            "/actions",
            {
                "actions": [
                    {
                        "type": "pointer",
                        "id": "mouse",
                        "parameters": {"pointerType": "mouse"},
                        "actions": [
                            start,
                            dict(type="pointerDown", button=0),
                            dict(start, x=start["x"] + 34, y=start["y"] + 18, duration=120),
                            dict(type="pointerUp", button=0),
                        ],
                    }
                ]
            },
        )
        dragged = js("document.getElementById('world').style.transform")
        assert dragged != before
        js("document.getElementById('plus').click()")
        transform = js("document.getElementById('world').style.transform")
        assert transform != dragged
        make_run(session, make_node(session, "1.数据质控", "New leaf"), inputs=[qc_chain["deg"]])
        wait("document.querySelectorAll('#graph .vertex').length===6")
        assert js("document.querySelectorAll('#graph .edge').length") == 5
        assert js("document.getElementById('world').style.transform") == transform
        wait("document.getElementById('detail').innerText.includes('resolution')")
        js("document.getElementById('refresh').click()")
        wait(
            "document.querySelector('#graph [aria-pressed=true]') && !document.getElementById('detail').hidden"
        )
        assert js("document.getElementById('world').style.transform") == transform
        time.sleep(0.25)
        req("/refresh", {})
        wait("document.getElementById('detail').innerText.includes('resolution')")
        assert js("document.getElementById('world').style.transform") == transform
        assert js("document.getElementById('downstream').getAttribute('aria-pressed')") == "true"
        js(
            "(document.getElementById('branch').value='"
            + branch["id"]
            + "',document.getElementById('filters').requestSubmit(),true)"
        )
        wait("document.querySelectorAll('#graph .vertex').length===3")
        js("document.getElementById('resetFilters').click()")
        wait("document.querySelectorAll('#graph .vertex').length===6")
        assert js(
            "performance.getEntriesByType('resource').every(x=>new URL(x.name).origin===location.origin)"
        )

    check_tabs(local_server.origin, exercise_tabs=exercise)


@pytest.mark.skipif(not os.getenv("BIOFLOW_TEST_GECKODRIVER"), reason="isolated browser required")
def test_file_drift_rejects_late_graph(local_server, session):  # noqa: F811
    import time

    from tests.integration.test_rc2_scope import output
    from tests.integration.test_rc3_proof import rewrite

    output(session)
    revision = session.revision

    def exercise(req, url):
        def js(expr):
            return req("/execute/sync", {"script": "return " + expr, "args": []})

        def wait(expr):
            for _ in range(120):
                if js(expr):
                    return
                time.sleep(0.1)
            raise AssertionError(expr)

        req("/url", {"url": url})
        wait("document.querySelector('.vertex.success')")
        js("""(window.original=window.fetch,window.fetch=async(...a)=>{
            const r=await original(...a);
            if(a[0].startsWith('/api/graph')&&!window.releaseGraph){
              return new Promise(resolve=>{window.releaseGraph=()=>resolve(r)});
            }
            return r;
        },document.getElementById('refresh').click(),true)""")
        wait("!!window.releaseGraph")
        rewrite(session.root / "1.数据质控/a.tsv", "same")
        changed = "!!document.querySelector('#graph:not([aria-busy]) .vertex.review')"
        wait(changed)
        js("(window.releaseGraph(),true)")
        time.sleep(0.35)
        assert js(changed)
        assert js("document.getElementById('graph').dataset.revision") == str(revision)

    check_tabs(local_server.origin, exercise_tabs=exercise)
    assert session.revision == revision
