"""Run inside the isolated Firefox harness on a disposable 10k/30k graph."""

import json
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from scripts.graph_benchmark import _build

from bioflow.runtime import Session
from bioflow.web.server import open_server
from tests.e2e.web_tabs import check_tabs


def measure(root):
    shape = _build(root, 10000, 20261214)
    with open_server(root, 0) as server, Session.open(project=root) as writer:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()

        def exercise(req, url):
            def js(expr):
                return req("/execute/sync", {"script": "return " + expr, "args": []})

            def wait(expr):
                end = time.monotonic() + 30
                while time.monotonic() < end:
                    if js(expr):
                        return
                    time.sleep(0.1)
                raise AssertionError(expr)

            started = time.monotonic()
            req("/url", {"url": url})
            wait(
                "document.getElementById('graph').dataset.edges==='30000' && document.querySelector('#map:not([hidden])')?.width>0"
            )
            initial = time.monotonic() - started
            assert js("document.getElementById('graph').dataset.nodes") == "10000"
            assert js("document.querySelectorAll('#cards *').length") == 0
            assert js("document.documentElement.scrollWidth<=innerWidth")
            sizes = "performance.getEntriesByType('resource').filter(x=>x.name.includes('/api/graph')).map(x=>x.decodedBodySize)"
            started = time.monotonic()
            js(
                "(document.getElementById('query').value='task-9999',document.getElementById('filters').requestSubmit(),true)"
            )
            wait("document.querySelectorAll('#graph .vertex').length===1")
            search = time.monotonic() - started
            js("document.querySelector('#graph .vertex').click()")
            wait("document.getElementById('detail').innerText.includes('task-9999')")
            js("document.getElementById('resetFilters').click()")
            wait("document.getElementById('graph').dataset.nodes==='10000'")
            started = time.monotonic()
            with writer.write() as tx:
                writer.event(tx, "dag_benchmark_update")
            wait("document.getElementById('activity').innerText.includes('dag_benchmark_update')")
            events = time.monotonic() - started
            wait(f"document.getElementById('graph').dataset.revision==='{writer.revision}'")
            payloads = js(sizes)
            assert len(payloads) >= 2 and payloads[-1] < 25000
            print(
                json.dumps(
                    dict(
                        **shape,
                        initial_s=initial,
                        search_s=search,
                        event_s=events,
                        updated_s=time.monotonic() - started,
                        sizes=payloads,
                    )
                ),
                flush=True,
            )

        try:
            check_tabs(server.origin, exercise_tabs=exercise)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    if not os.getenv("BIOFLOW_TEST_GECKODRIVER"):
        raise SystemExit("requires a pre-isolated local browser")
    with TemporaryDirectory() as d:
        measure(Path(d))
