"""Deterministic local graph baseline. Never opens a caller-supplied project."""

import argparse
import json
import math
import os
import platform
import random
import sqlite3
import statistics
import subprocess
import tempfile
import time
import tracemalloc
from contextlib import contextmanager
from pathlib import Path

import networkx

from bioflow import SCHEMA_VERSION, __version__
from bioflow.core.ids import now_iso
from bioflow.runtime import Session
from bioflow.services import modules, nodes, project


def topology(size, seed):
    if size < 64:
        raise ValueError("at least 64 runs")
    rng = random.Random(seed)
    edges = {(0, i) for i in range(1, 20)} | {(1, 3), (2, 3)}
    edges.update((i, i + 1) for i in range(21, size - 1))
    while len(edges) < 3 * size:
        a, b = rng.sample(range(21, size), 2)
        edges.add((min(a, b), max(a, b)))
    return sorted(edges)


def _build(root, size, seed):
    paths = ["1.A", "2.B"]
    for name in paths:
        (root / name).mkdir()
    project.init_project(root, name="benchmark")
    edges = topology(size, seed)
    stamp = now_iso()
    with Session.open(project=root) as s:
        for path in paths:
            modules.register_module(s, path=path)
        mids = [s.repo.module_by_relpath(p)["id"] for p in paths]
        with s.write() as tx:
            tx.conn.executemany(
                "INSERT INTO nodes(id,module_id,logical_name,method_type,created_at)"
                " VALUES(?,?,?,'synthetic',?)",
                ((f"n{i}", mids[i % 2], f"task-{i}", stamp) for i in range(size)),
            )
            tx.conn.executemany(
                "INSERT INTO runs(id,node_id,version,execution_status,validation_status,"
                " review_status,validity,method,params_json,env_json,input_complete,evidence_json,created_at)"
                " VALUES(?,?,1,'succeeded','unverified','exploratory','valid','synthetic','{}','{}',1,'{}',?)",
                ((f"r{i}", f"n{i}", stamp) for i in range(size)),
            )
            tx.conn.executemany(
                "INSERT INTO run_dependencies(parent_run_id,child_run_id,role) VALUES(?,?,'input')",
                ((f"r{a}", f"r{b}") for a, b in edges),
            )
            s.event(tx, "benchmark_created", payload={"seed": seed, "size": size})
    return {
        "runs": size,
        "edges": len(edges),
        "cross_module": sum((a - b) % 2 for a, b in edges),
        "seed": seed,
    }


@contextmanager
def _reader(root, storage):
    with Session.open(project=root, read_only=True) as s:
        if storage == "memory":
            # Copy a closed synthetic generation, not a production file.
            with sqlite3.connect(":memory:") as memory:
                s.db.connection.backup(memory)
                memory.row_factory = sqlite3.Row
                memory.execute("PRAGMA query_only=ON")
                s.db.close()
                s.db._conn = memory
        yield s


def _query(s, case):
    if case == "status":
        return project.project_status(s)["counts"]["runs"]
    if case == "local":
        return len(nodes.graph_view(s, run_id="r0")["nodes"])
    start = "r0" if case == "impact" else "r21"
    return len(nodes.preview_invalidation(s, start, "synthetic")["affected_runs"])


def _profile(s, case):
    conn = s.db.connection
    statements = rows = 0

    def count_sql(_):
        nonlocal statements
        statements += 1

    def count_row(cursor, row):
        nonlocal rows
        rows += 1
        return sqlite3.Row(cursor, row)

    original = conn.row_factory
    conn.set_trace_callback(count_sql)
    conn.row_factory = count_row
    tracemalloc.start()
    try:
        size = _query(s, case)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
        conn.row_factory = original
        conn.set_trace_callback(None)
    return {"peak_python_bytes": peak, "sql": statements, "rows": rows, "result_size": size}


def _measure(root, storage, case, cache, repeats, expected):
    samples = []

    def timed(s):
        start = time.perf_counter_ns()
        size = _query(s, case)
        samples.append(round((time.perf_counter_ns() - start) / 1e6, 4))
        if size != expected:
            raise ValueError(f"{case}: expected {expected}, got {size}")

    if cache == "cold":
        for _ in range(repeats):
            with _reader(root, storage) as s:
                timed(s)
        with _reader(root, storage) as s:
            profile = _profile(s, case)
    else:
        with _reader(root, storage) as s:
            _query(s, case)
            for _ in range(repeats):
                timed(s)
            profile = _profile(s, case)
    return {
        "storage": storage,
        "cache": cache,
        "case": case,
        **profile,
        "ms": samples,
        "median_ms": statistics.median(samples),
        "p95_ms": sorted(samples)[math.ceil(0.95 * repeats) - 1],
    }


def environment():
    cpu = platform.machine()
    if Path("/proc/cpuinfo").is_file():
        cpu = next(
            (
                line.split(":", 1)[1].strip()
                for line in Path("/proc/cpuinfo").read_text().splitlines()
                if line.startswith("model name")
            ),
            cpu,
        )
    return {
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "networkx": networkx.__version__,
        "bioflow": __version__,
        "schema": SCHEMA_VERSION,
    }


def measure(size, repeats, seed=20261214):
    if repeats < 1:
        raise ValueError("repeats must be positive")
    with tempfile.TemporaryDirectory(prefix="bioflow-graph-") as tmp:
        root = Path(tmp)
        shape = _build(root, size, seed)
        cases = []
        for storage in ("disk", "memory"):
            for case, count in (
                ("status", size),
                ("local", 20),
                ("impact", 20),
                ("cascade", size - 21),
            ):
                for cache in ("cold", "warm"):
                    cases.append(_measure(root, storage, case, cache, repeats, count))
        return {"shape": shape, "environment": environment(), "cases": cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000])
    parser.add_argument("--repeats", type=int, default=30)
    parser.add_argument("--seed", type=int, default=20261214)
    args = parser.parse_args()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    for n in args.sizes:
        result = measure(n, args.repeats, args.seed)
        print(json.dumps({"head": head, **result}, separators=(",", ":")), flush=True)
