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
        "status", "doctor", "validate", "progress_inspect", "index_stats", "params", "context"
    }
