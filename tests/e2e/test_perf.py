"""NFR-05 acceptance: large synthetic graph must stay responsive.

10,000 runs / 30,000 dependency edges, all synthetic. No file contents are read
(only metadata for registered artifacts), so the numbers reflect graph/SQL work.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from bioflow.core.ids import dumps, now_iso
from bioflow.runtime import Session
from bioflow.services import context as context_service
from bioflow.services import nodes as nodes_service
from bioflow.services import project as project_service

RUNS = 10_000
NODES = 500
EDGES = 30_000

pytestmark = pytest.mark.perf


def _bulk_build(session: Session) -> dict[str, str]:
    module = session.repo.module_by_relpath("1.数据质控")
    node_ids: list[str] = []
    now = now_iso()
    with session.write() as tx:
        conn = tx.conn
        conn.executemany(
            "INSERT INTO nodes(id, module_id, logical_name, method_type, created_at)"
            " VALUES (?,?,?,?,?)",
            [
                (f"node-{i}", module["id"], f"N{i}", "synthetic", now)
                for i in range(NODES)
            ],
        )
        node_ids = [f"node-{i}" for i in range(NODES)]
        runs = []
        for i in range(RUNS):
            runs.append(
                (
                    f"run-{i:05d}",
                    node_ids[i % NODES],
                    1 + i // NODES,
                    "succeeded",
                    "unverified",
                    "exploratory",
                    "valid" if i % 17 else "unknown",
                    None,
                    None,
                    "synthetic",
                    dumps({"i": i}),
                    "{}",
                    None,
                    1,
                    now,
                    now,
                    "{}",
                    now,
                )
            )
        conn.executemany(
            "INSERT INTO runs(id, node_id, version, execution_status, validation_status,"
            " review_status, validity, invalidation_reason, script_ref, method, params_json,"
            " env_json, command_json, input_complete, started_at, ended_at, evidence_json,"
            " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            runs,
        )
        edges = []
        for k in range(EDGES):
            parent = f"run-{k % (RUNS // 2):05d}"
            child = f"run-{RUNS // 2 + k % (RUNS // 2):05d}"
            if parent == child:
                continue
            edges.append((parent, child, "input"))
        conn.executemany(
            "INSERT OR IGNORE INTO run_dependencies(parent_run_id, child_run_id, role)"
            " VALUES (?,?,?)",
            edges,
        )
    return {"module_id": module["id"]}


@pytest.fixture(scope="module")
def big_project(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("bigproj") / "BigProject"
    root.mkdir()
    (root / "1.数据质控").mkdir()
    project_service.init_project(root, name="big")
    session = Session.open(project=str(root))
    session.repo.insert_module(name="1.数据质控", relpath="1.数据质控")
    _bulk_build(session)
    session.close()
    return root


def test_status_query_under_2s(big_project: Path) -> None:
    session = Session.open(project=str(big_project))
    try:
        start = time.perf_counter()
        status = project_service.project_status(session)
        elapsed = time.perf_counter() - start
        assert status["counts"]["runs"] == RUNS
        assert elapsed < 2.0, f"status took {elapsed:.2f}s"
    finally:
        session.close()


def test_context_query_under_2s(big_project: Path) -> None:
    session = Session.open(project=str(big_project))
    try:
        start = time.perf_counter()
        ctx = context_service.get_context(session, query="N1", top_k=5)
        elapsed = time.perf_counter() - start
        assert ctx["current_runs"]
        assert elapsed < 2.0, f"context took {elapsed:.2f}s"
    finally:
        session.close()


def test_cascade_preview_under_5s(big_project: Path) -> None:
    session = Session.open(project=str(big_project))
    try:
        start = time.perf_counter()
        preview = nodes_service.preview_invalidation(session, "run-00000", "synthetic")
        elapsed = time.perf_counter() - start
        assert len(preview["affected_runs"]) > 1
        assert elapsed < 5.0, f"cascade preview took {elapsed:.2f}s"
    finally:
        session.close()
