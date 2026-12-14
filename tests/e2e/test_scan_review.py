import json
import os
import re

import pytest

from bioflow.mcp import tools
from bioflow.services import plans
from tests.conftest import write_file
from tests.e2e.test_discovery import sample, scan


def snapshot(cli_env, *args):
    result = cli_env("scan", "--format", "html", *args)
    assert result.exit_code == 0, result.stdout
    assert result.stdout.startswith("<!doctype html>") and "<script src=" not in result.stdout
    assert "marker" not in result.stdout and "innerHTML" not in result.stdout
    match = re.search(
        r'<script id="snapshot" type="application/json">(.*?)</script>', result.stdout, re.S
    )
    assert match
    return json.loads(match[1])


def export(data):
    return {
        "version": 1,
        "snapshot": data["snapshot"],
        "scope": data["scope"],
        "modules": [m["path"] for m in data["modules"]],
        "scripts": [s["script"] for s in data["actions"]["runs"]],
        "files": [f["path"] for f in data["actions"]["files"] if f["refs"][0]["role"] != "script"],
        "dependencies": [
            {k: e[k] for k in ("producer", "consumer", "path")}
            for e in data["actions"]["dependencies"]
        ],
    }


def review_file(tmp_path, decision):
    path = tmp_path / "review.json"
    path.write_text(json.dumps(decision))
    return str(path)


def test_review_import_and_apply(cli_env, session, tmp_path):
    sample(session.root)
    write_file(session.root, "B/<demo>.py", 'open("unknown")')
    before = session.revision
    data = snapshot(cli_env, "-m", "A", "-m", "B")
    assert session.revision == before
    decision = export(data)
    decision["files"].remove("B/output.csv")
    decision["dependencies"] = [{"producer": "B/b.R", "consumer": "B/<demo>.py", "path": None}]
    file = review_file(tmp_path, decision)
    report = scan(cli_env, "--review", file)
    actions = report["actions"]
    assert [e["source"] for e in actions["dependencies"]] == ["manual"]
    assert not any(f["path"] == "B/output.csv" for f in actions["files"])
    assert next(f for f in actions["files"] if f["path"] == "A/4.Result/x.csv")["refs"] == [
        {"script": "A/1.Script/a.py", "role": "output"}
    ]
    assert session.revision == before
    plan = scan(cli_env, "--review", file, "--prepare")
    assert plan["plan"]["actions"] == actions
    os.unlink(file)
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    runs = {r["script_ref"]: r for r in session.repo.runs()}
    assert not session.repo.dependencies_of(runs["B/b.R"]["id"])
    assert (
        session.repo.dependencies_of(runs["B/<demo>.py"]["id"])[0]["parent_run_id"]
        == runs["B/b.R"]["id"]
    )
    assert all(r["validity"] == "unknown" for r in runs.values())


def test_review_module_only(cli_env, session, tmp_path):
    sample(session.root)
    data = snapshot(cli_env)
    choice = {**export(data), "modules": ["B"], "scripts": [], "files": [], "dependencies": []}
    plan = scan(cli_env, "--review", review_file(tmp_path, choice), "--prepare")
    assert plan["plan"]["actions"] == {
        "modules": ["B"],
        "runs": [],
        "files": [],
        "dependencies": [],
    }


@pytest.mark.parametrize(
    "fault",
    ["stale", "cycle", "outside", "wrong_file", "extra", "duplicate", "scope", "changed", "empty"],
)
def test_reject_review(cli_env, session, tmp_path, fault):
    sample(session.root)
    data = snapshot(cli_env)
    decision = export(data)
    edge = decision["dependencies"][0]
    if fault == "stale":
        decision["snapshot"] = "0" * 64
    if fault == "cycle":
        decision["dependencies"].append(
            {"producer": edge["consumer"], "consumer": edge["producer"], "path": None}
        )
    if fault == "outside":
        decision["files"].append("../outside")
    if fault == "wrong_file":
        edge["path"] = "B/output.csv"
    if fault == "extra":
        decision["accept"] = True
    if fault == "duplicate":
        decision["scripts"] *= 2
    if fault == "scope":
        decision["scope"] = ["B"]
    if fault == "changed":
        write_file(session.root, "B/b.R", "changed")
    if fault == "empty":
        decision["modules"] = []
        decision["scripts"] = []
        decision["files"] = []
        decision["dependencies"] = []
    before = session.revision
    result = cli_env("--json", "scan", "--review", review_file(tmp_path, decision), "--prepare")
    assert result.exit_code in (2, 4, 5, 7), result.stdout
    assert not json.loads(result.stdout)["ok"]
    assert session.revision == before and not session.repo.plans()


def test_delta_and_read_only_mcp(session, cli_env, monkeypatch):
    from bioflow.services import discovery

    sample(session.root)
    plan = scan(cli_env, "-m", "A", "-m", "B", "--with-runs", "--prepare")
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    rev = session.revision
    monkeypatch.setattr(
        discovery, "infer_io", lambda *_: pytest.fail("changes must not parse scripts")
    )
    assert scan(cli_env, "--changes")["changes"] == []
    root = session.root
    (root / "A/4.Result/x.csv").rename(root / "B/renamed.csv")
    script = root / "A/1.Script/a.py"
    st = script.stat()
    script.write_text(script.read_text().replace("marker", "change"))
    os.utime(script, ns=(st.st_atime_ns, st.st_mtime_ns))
    write_file(root, "B/new.txt")
    (root / "B/output.csv").unlink()
    changes = scan(cli_env, "--changes")["changes"]
    assert {row["path"]: row["status"] for row in changes} == {
        "A/1.Script/a.py": "modified",
        "B/renamed.csv": "moved",
        "B/new.txt": "added",
        "B/output.csv": "missing",
    }
    assert (
        next(row for row in changes if row["status"] == "moved")["previous_path"]
        == "A/4.Result/x.csv"
    )
    assert {i["path"] for i in scan(cli_env, "--changes", "-m", "A")["changes"]} == {
        "A/1.Script/a.py",
        "A/4.Result/x.csv",
    }
    first = tools.scan_project(root, section="changes", limit=2)
    assert first["ok"] and first["data"]["next_offset"] == 2
    assert first["data"]["items"] == changes[:2]
    assert session.revision == rev
    assert cli_env("--json", "scan", "--changes", "--prepare", "-m", "A").exit_code


def test_delta_exclusion(session, cli_env):
    sample(session.root)
    plan = scan(cli_env, "-m", "A", "--with-runs", "--prepare")
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    (session.root / "A/1.Script/.bioflow").mkdir()
    assert not scan(cli_env, "--changes", "-m", "A")["changes"]


def test_missing_restored_and_empty_scope(cli_env, session):
    from bioflow.services.artifacts import record_artifact
    from bioflow.storage.repositories import Repository

    (session.root / "Empty").mkdir()
    assert not scan(cli_env, "--changes", "-m", "Empty")["changes"]
    with session.write() as tx:
        record_artifact(
            Repository(tx.conn),
            root=session.root,
            bundle=session.bundle,
            relpath="Empty/later.txt",
            kind="input",
            ownership="external",
        )
        session.event(tx, "test_missing")
    write_file(session.root, "Empty/later.txt")
    assert scan(cli_env, "--changes", "-m", "Empty")["changes"] == [
        {"path": "Empty/later.txt", "status": "restored"}
    ]


def test_review_metadata_and_inferred_edge(cli_env, session, tmp_path):
    sample(session.root)
    decision = export(snapshot(cli_env, "-m", "A", "-m", "B"))
    file = review_file(tmp_path, decision)
    report = scan(cli_env, "--review", file)
    assert report["actions"]["dependencies"][0]["output_line"] == 3
    assert "拟登记" in cli_env("scan", "--review", file).stdout
    write_file(session.root, "B/output.csv", "change file identity")
    assert cli_env("--json", "scan", "--review", file, "--prepare").exit_code == 4
    assert not session.repo.plans()


def test_malformed_or_linked_choice(cli_env, tmp_path):
    file = tmp_path / "bad.json"
    file.write_text('{"private":"secret"}')
    link = tmp_path / "link.json"
    link.symlink_to(file)
    for path in (file, link):
        result = cli_env("--json", "scan", "--review", str(path), "--prepare")
        assert result.exit_code == 2 and "secret" not in result.stdout


def test_manual_link_is_auditable(cli_env, session, tmp_path):
    sample(session.root)
    decision = export(snapshot(cli_env, "-m", "A", "-m", "B"))
    decision["dependencies"][0]["path"] = None
    plan = scan(cli_env, "--review", review_file(tmp_path, decision), "--prepare")
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    child = next(r for r in session.repo.runs() if r["script_ref"] == "B/b.R")
    assert session.repo.dependencies_of(child["id"])[0]["role"] == "manual"
