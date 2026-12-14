import json
import os
from pathlib import Path

import pytest

from bioflow.core.errors import ConflictError, SafetyError
from bioflow.services import plans
from tests.conftest import write_file


def scan(cli_env, *args, project=None):
    result = cli_env("--json", "scan", *args, project=project)
    assert result.exit_code == 0, result.stdout
    return json.loads(result.stdout)["data"]


def sample(root):
    write_file(
        root,
        "A/1.Script/a.py",
        'from pathlib import Path\nPath("marker").touch()\nopen("A/4.Result/x.csv","w")\n',
    )
    write_file(root, "A/4.Result/x.csv")
    write_file(root, "B/b.R", 'x <- read.csv("A/4.Result/x.csv")\nwrite.csv(x, "output.csv")')
    write_file(root, "B/output.csv")


def test_standalone_preview(cli_env, tmp_path, monkeypatch):
    root = tmp_path / "existing"
    sample(root)
    monkeypatch.chdir(root)
    before = set(root.rglob("*"))
    data = scan(cli_env, project=root)
    assert not data["initialized"]
    assert [m["path"] for m in data["modules"]] == ["A", "B"]
    assert data["dependencies"] == [
        {
            "producer": "A/1.Script/a.py",
            "consumer": "B/b.R",
            "path": "A/4.Result/x.csv",
            "output_line": 3,
            "input_line": 1,
        }
    ]
    assert data["scripts"][1]["references"][1]["path"] == "B/output.csv"
    assert cli_env("--json", "scan", "--module", "A", "--prepare", project=root).exit_code
    assert set(root.rglob("*")) == before


def test_discovery_plan(session, cli_env):
    sample(session.root)
    rev = session.revision
    args = ("--module", "A", "--module", "B", "--with-runs")
    assert len(scan(cli_env, *args)["dependencies"]) == 1
    assert session.revision == rev
    plan = scan(cli_env, *args, "--prepare")
    assert not session.repo.module_by_relpath("A")
    with pytest.raises(SafetyError):
        plans.approve_plan(session, plan["id"])
    with pytest.raises(SafetyError):
        plans.apply_plan(session, plan["id"])
    result = cli_env("--json", "plan", "apply", plan["id"], "--digest", plan["digest"])
    assert result.exit_code == 0, result.stdout
    runs = {r["script_ref"]: r for r in session.repo.runs()}
    assert len(runs) == 2
    for r in runs.values():
        assert r["execution_status"] == r["validity"] == "unknown"
        assert r["validation_status"] == "unverified" and r["review_status"] == "exploratory"
        assert not r["input_complete"]
    parent, child = runs["A/1.Script/a.py"], runs["B/b.R"]
    assert session.repo.dependencies_of(child["id"])[0]["parent_run_id"] == parent["id"]
    assert len(session.repo.artifacts()) == 4
    assert all(a["protected"] and a["ownership"] == "external" for a in session.repo.artifacts())
    assert session.revision == rev + 2
    assert all(s["registered"] for s in scan(cli_env, *args)["scripts"])
    assert cli_env("--json", "scan", *args, "--prepare").exit_code


def test_modules_only_and_selection(session, cli_env):
    sample(session.root)
    assert cli_env("--json", "scan", "--prepare").exit_code
    plan = scan(cli_env, "--module", "A", "--prepare")
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    assert session.repo.module_by_relpath("A") and not session.repo.module_by_relpath("B")
    assert not session.repo.runs() and not session.repo.artifacts()


@pytest.mark.parametrize("change", ["script", "result", "link"])
def test_changed_after_preview(change, session, cli_env):
    sample(session.root)
    plan = scan(cli_env, "-m", "A", "--with-runs", "--prepare")
    script = session.root / "A/1.Script/a.py"
    if change == "script":
        stat = script.stat()
        script.write_text(script.read_text().replace("marker", "change"))
        os.utime(script, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    elif change == "link":
        script.unlink()
        script.symlink_to(session.root / "B/b.R")
    else:
        write_file(session.root, "A/4.Result/x.csv", "different")
    with pytest.raises(ConflictError):
        plans.apply_plan(session, plan["id"], digest=plan["digest"])
    assert not session.repo.module_by_relpath("A")
    assert session.repo.plan(plan["id"])["status"] == "prepared"


def test_exclusions_and_redaction(session, cli_env, monkeypatch):
    root = session.root
    for sub in [
        "Database",
        "BioFlow",
        "Bio-skill",
        ".secret",
        "A/.cache",
        "A/node_modules",
        "A/nested",
    ]:
        write_file(root, sub + "/hidden.py")
    (root / "A/nested/.bioflow").mkdir()
    (root / "A/link.py").symlink_to(root / "Database/hidden.py")
    write_file(root, "A/data.rds")
    write_file(
        root,
        "A/read.py",
        'open("/private/SECRET")\nopen("../SECRET")\nopen("https://SECRET")\nopen(f())\nopen("data.rds")',
    )
    original = Path.open

    def guarded(path, *args, **kwargs):
        assert path.name not in {"hidden.py", "data.rds", "link.py"}
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    data = scan(cli_env)
    assert "SECRET" not in str(data)
    assert [s["path"] for s in data["scripts"]] == ["A/read.py"]
    assert len(data["scripts"][0]["unresolved"]) == 4
    assert cli_env("--json", "scan", "-m", "Database", "--prepare").exit_code


def test_ambiguous_writers_and_cycle(session, cli_env):
    for file in ["x", "y", "z"]:
        write_file(session.root, "A/" + file)
    write_file(session.root, "A/a.py", 'open("x","w")\nopen("y")\nopen("z","w")')
    write_file(session.root, "A/b.R", 'readLines("x")\nwriteLines(obj,"y")\nwriteLines(obj,"z")')
    write_file(session.root, "A/c.sh", "cat z")
    data = scan(cli_env, "-m", "A", "--with-runs")
    assert not data["dependencies"]
    assert {i["reason"] for i in data["conflicts"]} == {"multiple_writers", "cycle"}


def test_mcp_pages(session):
    from bioflow.mcp import tools

    sample(session.root)
    before = session.revision
    result = tools.scan_project(session.root, section="scripts", limit=1)
    assert result["ok"]
    data = result["data"]
    assert data["totals"]["dependencies"] == 1
    assert data["next_offset"] == 1 and data["items"][0]["path"] == "A/1.Script/a.py"
    assert "sha256" not in str(result) and "marker" not in str(result)
    second = tools.scan_project(session.root, section="scripts", limit=1, offset=1)["data"]
    assert second["next_offset"] is None and second["items"][0]["path"] == "B/b.R"
    refs = tools.scan_project(session.root, section="references")["data"]
    assert refs["items"][0]["script"] == "A/1.Script/a.py" and refs["items"][0]["line"] == 3
    assert not tools.scan_project(session.root, modules=["../outside"])["ok"]
    assert not tools.scan_project(session.root, limit=101)["ok"]
    assert session.revision == before


def test_config_and_ambiguous(cli_env, tmp_path):
    root = tmp_path / "custom"
    write_file(
        root,
        "bioflow.yaml",
        "directories:\n  database: Backup\n  result: exported\n  protected: [Private]\n",
    )
    for folder in ("Private", "Backup", "A", "A/exported"):
        write_file(root, folder + "/file.csv")
    write_file(root, "A/exported/a.py", 'open("file.csv")')
    data = scan(cli_env, project=root)
    assert [m["path"] for m in data["modules"]] == ["A"]
    assert data["modules"][0]["counts"]["result"] == 1
    assert data["scripts"][0]["unresolved"][0]["reason"] == "ambiguous"


def test_script_choice_and_unreadable(session, cli_env):
    sample(session.root)
    write_file(session.root, "B/huge.py", " " * 524289)
    write_file(session.root, "B/invalid.py", "if :")
    data = scan(cli_env, "-m", "B", "--dry-run")
    assert {s.get("skipped") for s in data["scripts"]} == {None, "too_large", "unsupported_source"}
    plan = scan(
        cli_env, "-m", "A", "-m", "B", "--with-runs", "--script", "A/1.Script/a.py", "--prepare"
    )
    assert not plan["plan"]["actions"]["dependencies"]
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    assert [r["script_ref"] for r in session.repo.runs()] == ["A/1.Script/a.py"]
    assert cli_env("scan", "-m", "A").exit_code == 0


def test_registered_file_and_same_node(session, cli_env):
    from tests.conftest import make_node, make_run

    sample(session.root)
    node = make_node(session, "1.数据质控", "old")
    make_run(session, node, outputs=["A/4.Result/x.csv"])
    report = scan(cli_env, "-m", "A", "-m", "B", "--with-runs")
    assert not report["actions"]["dependencies"]
    assert {c["reason"] for c in report["conflicts"]} == {"registered_artifact"}
    assert not any(f["path"] == "A/4.Result/x.csv" for f in report["actions"]["files"])
    write_file(session.root, "1.数据质控/conflict.py", 'open("x")')
    make_node(session, "1.数据质控", "conflict.py")
    report = scan(cli_env, "-m", "1.数据质控", "--with-runs")
    assert not report["actions"]["runs"]
    assert report["conflicts"][0]["reason"] == "node_exists"


def test_atomicity_and_html(session, cli_env, monkeypatch):
    from bioflow.services import discovery

    sample(session.root)
    plan = scan(cli_env, "-m", "A", "-m", "B", "--with-runs", "--prepare")

    def abort(*args, **kwargs):
        raise ConflictError("synthetic")

    with monkeypatch.context() as context:
        context.setattr(discovery, "record_artifact", abort)
        with pytest.raises(ConflictError):
            plans.apply_plan(session, plan["id"], digest=plan["digest"])
    assert not session.repo.runs() and not session.repo.module_by_relpath("A")
    result = plans.apply_plan(session, plan["id"], digest=plan["digest"])
    html = cli_env("graph", "--format", "html").stdout
    assert all(rid in html for rid in result["run_ids"])
    graph = json.loads(cli_env("graph", "--format", "json").stdout)
    assert len(graph["edges"]) == 1
