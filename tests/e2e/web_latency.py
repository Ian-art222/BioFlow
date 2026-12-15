"""Optional offline scale gate. Requires a local Firefox and geckodriver."""

import json
import math
import os
import tempfile
import time
from pathlib import Path
from threading import Thread

from scripts.graph_benchmark import _build, environment

from bioflow.runtime import Session
from bioflow.web.server import open_server
from tests.e2e.web_tabs import check_tabs


def measure(root, repeats):
    with open_server(root, 0) as server, Session.open(project=root) as writer:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        readings = {}

        def timed(request, url):
            for mode in ("cold", "warm"):
                values = []
                os.environ["BIOFLOW_QUERY_CACHE"] = "0" if mode == "cold" else "1"
                for i in range(repeats):
                    if mode == "cold":
                        request("/url", {"url": "about:blank"})
                    marker = f"trial_{mode}_{i:03d}"
                    with writer.write() as tx:
                        writer.event(tx, marker)
                    start = time.perf_counter()
                    if mode == "cold":
                        request("/url", {"url": url})
                    while True:
                        value = request(
                            "/execute/sync",
                            {
                                "script": "return document.getElementById('activity')?.innerText || ''",
                                "args": [],
                            },
                        )
                        if marker in value:
                            break
                        if time.perf_counter() - start > 20:
                            raise RuntimeError("Event missing: " + marker)
                        time.sleep(0.02)
                    values.append(round((time.perf_counter() - start) * 1000, 3))
                readings[mode] = {
                    "ms": values,
                    "p95_ms": sorted(values)[math.ceil(0.95 * len(values)) - 1],
                }

        try:
            check_tabs(server.origin, exercise_tabs=timed)
        finally:
            server.shutdown()
            thread.join()
        return readings


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shape = _build(root, 10000, 20261214)
        data = measure(root, 30)
        print(json.dumps({"environment": environment(), "shape": shape, "events": data}))
        if max(row["p95_ms"] for row in data.values()) > 2000:
            raise SystemExit("browser event P95 exceeds 2 seconds")
