"""Shared fixtures: real temporary projects, synthetic data only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from bioflow.core.models import FinishSpec, OutputSpec, RunSpec
from bioflow.runtime import Session
from bioflow.services import modules as modules_service
from bioflow.services import nodes as nodes_service
from bioflow.services import project as project_service


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "Project"
    root.mkdir()
    (root / "1.数据质控").mkdir()
    (root / "2.细胞聚类").mkdir()
    (root / "Database" / "RawData").mkdir(parents=True)
    (root / "Database" / "RawData" / "raw_counts.mtx").write_text("raw", encoding="utf-8")
    project_service.init_project(root, name="test-project", language="zh-CN")
    return root


@pytest.fixture
def session(project_root: Path):
    s = Session.open(project=str(project_root))
    for path in ("1.数据质控", "2.细胞聚类"):
        modules_service.register_module(s, path=path)
    yield s
    s.close()


def write_file(root: Path, relpath: str, content: str = "data") -> Path:
    path = root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def make_node(session: Session, module: str, name: str, method: str | None = None) -> str:
    module_row = session.repo.module_by_relpath(module) or session.repo.module_by_name(module)
    assert module_row is not None
    return nodes_service.create_node(
        session, module_id=module_row["id"], logical_name=name, method_type=method
    )["node"]["id"]


def make_run(
    session: Session,
    node_id: str,
    *,
    inputs: list[str] | None = None,
    params: dict[str, Any] | None = None,
    outputs: list[str] | None = None,
    status: str = "succeeded",
    method: str = "test-method",
    script: str | None = None,
    input_complete: bool = True,
) -> str:
    spec = RunSpec(
        method=method,
        inputs=[{"run_id": rid, "role": "input"} for rid in (inputs or [])],
        script={"path": script} if script else None,
        parameters=params or {},
        input_complete=input_complete,
    )
    run = nodes_service.register_run(session, node_id, spec)
    run_id = run["run"]["id"]
    outs = []
    for relpath in outputs or []:
        write_file(session.root, relpath, content=f"result-{relpath}")
        outs.append(OutputSpec(relpath=relpath))
    nodes_service.finish_run(
        session,
        run_id,
        FinishSpec(execution_status=status, outputs=outs, exit_code=0 if status == "succeeded" else 1),
    )
    return run_id


@pytest.fixture
def live_chain(session):
    write_file(session.root, "1.数据质控/1.Script/01.Script-QC.R", "# synthetic")
    return _qc_chain(session, suffix="tsv")


@pytest.fixture
def qc_chain(session: Session) -> dict[str, str]:
    return _qc_chain(session)


def _qc_chain(session, *, suffix="rds"):
    """QC -> Harmony -> Cluster -> (Annotation, DEG), plus an independent QC_v2 branch."""
    node_qc = make_node(session, "1.数据质控", "QC")
    qc = make_run(
        session,
        node_qc,
        params={"min_cells": 3},
        outputs=[f"1.数据质控/4.Result/qc_v1.{suffix}"],
        script="1.数据质控/1.Script/01.Script-QC.R",
    )
    node_harmony = make_node(session, "2.细胞聚类", "Harmony")
    harmony = make_run(
        session,
        node_harmony,
        inputs=[qc],
        params={"theta": 2},
        outputs=[f"2.细胞聚类/4.Result/harmony_v1.{suffix}"],
    )
    node_cluster = make_node(session, "2.细胞聚类", "Cluster")
    cluster = make_run(
        session,
        node_cluster,
        inputs=[harmony],
        params={"resolution": 0.8},
        outputs=[f"2.细胞聚类/4.Result/cluster_v1.{suffix}"],
    )
    node_anno = make_node(session, "2.细胞聚类", "Annotation")
    anno = make_run(
        session,
        node_anno,
        inputs=[cluster],
        outputs=[f"2.细胞聚类/4.Result/anno_v1.{suffix}"],
    )
    node_deg = make_node(session, "2.细胞聚类", "DEG")
    deg = make_run(
        session,
        node_deg,
        inputs=[cluster],
        outputs=["2.细胞聚类/4.Result/deg_v1.csv"],
    )
    return {
        "qc": qc,
        "harmony": harmony,
        "cluster": cluster,
        "annotation": anno,
        "deg": deg,
        "node_qc": node_qc,
        "node_harmony": node_harmony,
        "node_cluster": node_cluster,
    }


@pytest.fixture
def cli_env(project_root: Path, monkeypatch):
    """Run the CLI in-process against the temp project."""
    from typer.testing import CliRunner

    from bioflow.cli.main import app

    runner = CliRunner()

    def run(*args: str, project: Path | None = None):
        base = ["--project", str(project or project_root)]
        return runner.invoke(app, [*base, *args], catch_exceptions=False)

    return run


def json_payload(result) -> dict[str, Any]:
    return json.loads(result.stdout)
