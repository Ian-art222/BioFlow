from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from bioflow.runtime import Session

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "readonly_acceptance.py"


def test_readonly_acceptance_passes_and_changes_nothing(project_root: Path) -> None:
    session = Session.open(project=str(project_root))
    session.close()
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{REPO / 'src'}{os.pathsep}{env.get('PYTHONPATH', '')}"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--project", str(project_root)],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report["ok"] is True
    assert report["read_only_verified"] is True
    assert report["changed_files"] == []
    assert report["failed_commands"] == []
    assert set(report["commands"]) == {
        "status",
        "doctor",
        "validate",
        "progress_inspect",
        "index_stats",
        "params",
        "context",
    }


def test_metadata_includes_state_without_opening_user_files(project_root, monkeypatch):
    from scripts.readonly_acceptance import snapshot

    (project_root / "data.bam").write_bytes(b"synthetic")
    with monkeypatch.context() as patch:
        patch.setattr(
            Path, "open", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("read contents"))
        )
        data = snapshot(project_root)
    assert ".bioflow/state.sqlite" in data and "data.bam" in data


def test_report_cannot_overwrite_project(project_root):
    target = project_root / "bioflow.yaml"
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--project",
            str(project_root),
            "--out",
            str(target),
            "--bioflow",
            "/bin/false",
        ],
        capture_output=True,
    )
    assert proc.returncode == 2


def test_extended_documents_require_supported_templates(project_root):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--project", str(project_root), "--extended"],
        capture_output=True,
        text=True,
        timeout=120,
        env=dict(os.environ, PYTHONPATH=str(REPO / "src")),
    )
    assert proc.returncode == 1
    report = json.loads(proc.stdout)
    assert report["read_only_verified"] and report["changes"] == 0
    assert len(report["commands"]) == 10
    assert {"params_inspect", "progress_inspect"} <= set(report["failed_commands"])
    assert all(item["elapsed_s"] >= 0 for item in report["commands"].values())


def test_acceptance_checks_root_metadata(tmp_path):
    from scripts.readonly_acceptance import snapshot

    before = snapshot(tmp_path)
    tmp_path.chmod(0o500)
    assert snapshot(tmp_path)["."] != before["."]
