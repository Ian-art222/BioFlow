import json
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from bioflow.cli.main import app
from bioflow.core.errors import ConflictError, SafetyError, StorageError
from bioflow.runtime import Session
from bioflow.services import plans, scaffold

PROGRAM = "BioFlow/bioflow/runtime.py"


def command(root, *args):
    result = CliRunner().invoke(app, ["--project", str(root), "--json", *args])
    assert result.exit_code == 0, result.output or result.exception
    return json.loads(result.stdout)["data"]


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "工作区 A"
    with monkeypatch.context() as patch:
        original = scaffold._assets

        def older():
            files = original()
            files[PROGRAM] += b"\n# previous build\n"
            files["BioFlow/VERSION"] = b"0.1.9\n"
            return files

        patch.setattr(scaffold, "_assets", older)
        scaffold.init_workspace(root)
    return root


def test_upgrade_preserves_user_files_and_backs_up_program(workspace):
    root = workspace
    protected = [
        "AGENTS.md",
        ".gitignore",
        "Bio-skill/bioflow-project/SKILL.md",
        "Project_Progress.txt",
        "Database/RawData/readme.txt",
    ]
    for rel in protected:
        (root / rel).write_text("用户内容")
    config = (root / "bioflow.yaml").read_bytes()
    old = (root / PROGRAM).read_bytes()
    with Session.open(project=root) as s:
        revision, project = s.revision, s.project_id
        preview = command(root, "workspace", "upgrade", "--dry-run")
        assert not preview["blocked"] and PROGRAM in preview["changed"]
        assert preview["from_version"] == "0.1.9" and s.revision == revision
        assert not (root / ".bioflow/upgrades").exists()
        record = command(root, "workspace", "upgrade", "--prepare")
        assert s.revision == revision + 1 and (root / PROGRAM).read_bytes() == old
        result = command(root, "plan", "apply", record["id"], "--digest", record["digest"])
        assert (root / result["backup"] / "bioflow/runtime.py").read_bytes() == old
        assert (root / PROGRAM).read_bytes() == scaffold._assets()[PROGRAM]
        assert all((root / rel).read_text() == "用户内容" for rel in protected)
        assert (root / "bioflow.yaml").read_bytes() == config
        assert s.revision == revision + 2 and s.project_id == project
        assert s.repo.plan(record["id"])["status"] == "applied"
        assert s.repo.events(limit=1)[0]["action"] == "plan_applied:workspace_upgrade"
        again = command(root, "workspace", "upgrade", "--prepare")
        assert again["up_to_date"] and s.revision == revision + 2
    status = subprocess.check_output([sys.executable, str(root / "BioFlow"), "--json", "status"])
    assert json.loads(status)["project_id"] == project
    assert not scaffold.init_workspace(root, dry_run=True)["blocked"]


@pytest.mark.parametrize("action", ["edit", "extra", "symlink", "downgrade"])
def test_upgrade_blocks_unmanaged_changes(workspace, action, monkeypatch):
    from bioflow.services import upgrades

    if action == "edit":
        (workspace / PROGRAM).write_text("custom")
    elif action == "extra":
        (workspace / "BioFlow/notes.txt").write_text("notes")
    elif action == "symlink":
        (workspace / "BioFlow/link").symlink_to(workspace / "Database")
    else:
        original = scaffold._assets
        monkeypatch.setattr(
            scaffold, "_assets", lambda: {**original(), "BioFlow/VERSION": b"0.1.8\n"}
        )
    with Session.open(project=workspace) as s:
        before = s.revision
        with pytest.raises((SafetyError, ConflictError)):
            upgrades.upgrade_workspace(s, prepare=True)
        assert s.revision == before and not s.repo.plans()


def test_upgrade_rechecks_installation_and_source(workspace, monkeypatch):
    from bioflow.services import upgrades

    with Session.open(project=workspace) as s:
        record = upgrades.upgrade_workspace(s, prepare=True)
        original = scaffold._assets
        with monkeypatch.context() as patch:
            patch.setattr(scaffold, "_assets", lambda: {**original(), PROGRAM: b"new build"})
            with pytest.raises(ConflictError):
                plans.apply_plan(s, record["id"], digest=record["digest"])
        with pytest.raises(SafetyError):
            plans.apply_plan(s, record["id"])
        (workspace / PROGRAM).write_text("edited after preview")
        with pytest.raises(ConflictError):
            plans.apply_plan(s, record["id"], digest=record["digest"])
        assert (workspace / PROGRAM).read_text() == "edited after preview"
        assert s.repo.plan(record["id"])["status"] == "prepared"


def test_upgrade_rolls_back_after_switch(workspace, monkeypatch):
    from bioflow.services import upgrades

    with Session.open(project=workspace) as s:
        record = upgrades.upgrade_workspace(s, prepare=True)
        original = (workspace / PROGRAM).read_bytes()
        revision = s.revision
        with monkeypatch.context() as patch:

            def fail(*args, **kwargs):
                assert (workspace / PROGRAM).read_bytes() != original
                raise OSError("audit unavailable")

            patch.setattr(s, "event", fail)
            with pytest.raises(StorageError):
                plans.apply_plan(s, record["id"], digest=record["digest"])
        assert (workspace / PROGRAM).read_bytes() == original and s.revision == revision
        assert s.repo.plan(record["id"])["status"] == "prepared"
        plans.apply_plan(s, record["id"], digest=record["digest"])


def test_upgrade_resumes_after_interrupted_exchange(workspace, monkeypatch):
    from bioflow.services import upgrades

    with Session.open(project=workspace) as s:
        record = upgrades.upgrade_workspace(s, prepare=True)
        revision = s.revision
        original = (workspace / PROGRAM).read_bytes()
        exchange = upgrades._exchange

        def interrupt(program, backup):
            exchange(program, backup)
            raise SystemExit("simulated process interruption")

        with monkeypatch.context() as patch:
            patch.setattr(upgrades, "_exchange", interrupt)
            with pytest.raises(SystemExit):
                plans.apply_plan(s, record["id"], digest=record["digest"])
        assert s.revision == revision and (workspace / PROGRAM).read_bytes() != original
        result = plans.apply_plan(s, record["id"], digest=record["digest"])
        assert result["recovered"]
        assert (workspace / result["backup"] / "bioflow/runtime.py").read_bytes() == original
        assert (workspace / PROGRAM).read_bytes() == scaffold._assets()[PROGRAM]
        assert s.revision == revision + 1


def test_upgrade_preview_never_migrates_database(workspace):
    import sqlite3

    database = workspace / ".bioflow/state.sqlite"
    conn = sqlite3.connect(database)
    conn.execute("PRAGMA user_version = 3")
    conn.close()
    before = database.read_bytes()
    command(workspace, "workspace", "upgrade", "--dry-run")
    assert database.read_bytes() == before


def test_explicit_rollback_and_tamper_check(workspace):
    original = (workspace / PROGRAM).read_bytes()
    up = command(workspace, "workspace", "upgrade", "--prepare")
    result = command(workspace, "plan", "apply", up["id"], "--digest", up["digest"])
    (workspace / "AGENTS.md").write_text("keep")
    args = ("workspace", "rollback", up["id"])
    preview = command(workspace, *args, "--dry-run")
    assert preview["to_version"] == "0.1.9"
    record = command(workspace, *args, "--prepare")
    path = workspace / result["backup"] / "bioflow/runtime.py"
    path.write_text("changed")
    with Session.open(project=workspace) as session:
        with pytest.raises(ConflictError):
            plans.apply_plan(session, record["id"], digest=record["digest"])
        with pytest.raises(SafetyError):
            plans.approve_plan(session, record["id"])
    path.write_bytes(original)
    command(workspace, "plan", "apply", record["id"], "--digest", record["digest"])
    assert (workspace / PROGRAM).read_bytes() == original
    assert (workspace / "AGENTS.md").read_text() == "keep"
    assert path.read_bytes() == scaffold._assets()[PROGRAM]


def test_portable_includes_web_and_matches_code(tmp_path):
    from pathlib import Path

    import bioflow

    root = tmp_path / "portable"
    scaffold.init_workspace(root)
    package = Path(bioflow.__file__).parent
    target = root / "BioFlow/bioflow"
    for path in package.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".sql", ".css", ".js", ".html"}:
            assert (target / path.relative_to(package)).read_bytes() == path.read_bytes()
    assert command(root, "workspace", "upgrade", "--dry-run")["up_to_date"]


def test_release_candidate_ordering():
    from bioflow.services.upgrades import _version

    assert _version("1.0.7") < _version("4.0.0rc1") < _version("4.0.0rc2") < _version("4.0.0rc3") < _version("4.0.0")
    for value in ("4.0.0rc", "4.0.0dev", "4.0.0rc-1", "4.0.0rc1.x"):
        with pytest.raises(ConflictError):
            _version(value)
