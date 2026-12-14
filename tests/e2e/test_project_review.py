import json

import pytest

from bioflow.core.models import CheckpointSpec, RunSpec
from bioflow.mcp import tools
from bioflow.services import checkpoints, nodes, plans
from bioflow.storage.repositories import Repository
from tests.conftest import make_node, make_run, write_file
from tests.e2e.test_dependency_versions import call
from tests.e2e.test_html_graph import extract


def choice(cli_env, q):
    snapshot = extract(cli_env("dashboard", "--format", "html").stdout)
    return {
        "version": 1,
        "snapshot": snapshot["edit_snapshot"],
        "source_run_id": q["cluster"],
        "parents": [q["qc"]],
        "reason": "重新核对输入",
    }


def test_browser_decision(session, cli_env, qc_chain, tmp_path):
    q = qc_chain
    before = session.revision
    path = tmp_path / "dependency.json"
    path.write_text(json.dumps(choice(cli_env, q)))
    args = ("dependency", "review", str(path))
    preview = call(cli_env, *args)
    assert preview["added"] == [q["qc"]] and preview["removed"] == [q["harmony"]]
    assert session.revision == before
    plan = call(cli_env, *args, "--prepare")
    assert session.repo.max_version(q["node_cluster"]) == 1
    path.unlink()
    new = plans.apply_plan(session, plan["id"], digest=plan["digest"])["run_id"]
    assert session.repo.dependencies_of(new)[0]["parent_run_id"] == q["qc"]
    assert session.repo.dependencies_of(q["cluster"])[0]["parent_run_id"] == q["harmony"]
    assert session.repo.run(new)["validity"] == "unknown"


@pytest.mark.parametrize(
    "case",
    [
        "stale",
        "foreign",
        "duplicate",
        "noop",
        "self",
        "cycle",
        "prefix",
        "unknown",
        "extra",
        "reason",
        "link",
    ],
)
def test_bad_decision(case, session, cli_env, qc_chain, tmp_path):
    q = qc_chain
    doc = choice(cli_env, q)
    path = tmp_path / "dependency.json"
    if case == "stale":
        make_node(session, "1.数据质控", "another")
    if case == "foreign":
        doc["snapshot"] = "1" * 64
    if case == "duplicate":
        doc["parents"] *= 2
    if case == "noop":
        doc["parents"] = [q["harmony"]]
    if case == "self":
        doc["parents"] = [q["cluster"]]
    if case == "cycle":
        doc["parents"] = [q["deg"]]
    if case == "prefix":
        doc["parents"] = [q["qc"][:8]]
    if case == "unknown":
        doc["parents"] = ["bad"]
    if case == "extra":
        doc["run"] = True
    if case == "reason":
        doc["reason"] = "  "
    path.write_text(json.dumps(doc))
    if case == "link":
        link = tmp_path / "link.json"
        link.symlink_to(path)
        path = link
    before = session.revision
    result = cli_env("--json", "dependency", "review", str(path), "--prepare")
    assert result.exit_code and not json.loads(result.stdout)["ok"]
    assert session.revision == before


def test_health_audit_and_pagination(cli_env, session, qc_chain):
    q = qc_chain
    node = make_node(session, "1.数据质控", "new")
    nodes.register_run(session, node, RunSpec(method="demo", input_complete=False))
    with session.write() as tx:
        repo = Repository(tx.conn)
        repo.update_run(q["qc"], validity="invalidated")
        repo.add_dependency(q["cluster"], q["qc"])
        out = next(a for a in repo.refs_of_run(q["qc"]) if a["ref_role"] == "output")
        repo.add_ref(q["deg"], out["id"], "input")
        session.event(tx, "synthetic_bad_graph")
    rev = session.revision
    data = call(cli_env, "health")
    assert {
        "dependency_cycle",
        "unusable_parent",
        "unlinked_input",
        "unfinished_run",
        "input_incomplete",
        "file_missing",
    } <= set(data["by_code"])
    assert data["status"] == "error"
    errors = call(cli_env, "health", "--severity", "error")
    assert errors["issues"] and all(i["severity"] == "error" for i in errors["issues"])
    assert tools.get_project_health(session.root, limit=1)["data"]["next_offset"] == 1
    assert not tools.get_project_health(session.root, limit=101)["ok"]
    assert not tools.get_project_health(session.root, severity="unknown")["ok"]
    snap = extract(cli_env("dashboard", "--format", "html").stdout)
    assert snap["health"]["by_code"] == data["by_code"]
    brief = tools.get_dashboard(session.root)["data"]["health"]
    assert brief["status"] == "error" and "issues" not in brief
    assert session.revision == rev


def test_health_document_changes_and_drift(session, cli_env, qc_chain):
    from bioflow.services import document_state

    path = "1.数据质控/4.Result/qc_v1.rds"
    write_file(session.root, path, "new synthetic file")
    original = document_state.document_state

    def docs(s):
        data, alerts = original(s)
        data["progress"]["stale"] = True
        return data, alerts

    from unittest.mock import patch

    from bioflow.services import project

    with patch.object(project, "document_state", docs):
        info = call(cli_env, "health")
    assert info["by_code"]["file_modified"] == 1
    assert info["by_code"]["document_stale"] == 1
    assert next(i for i in info["issues"] if i["code"] == "file_modified")["path"] == path


def test_handoff_without_checkpoint(session, cli_env):
    report = call(cli_env, "handoff")
    assert report["checkpoint"] is None and report["changes_since"] is None
    assert report["health"]["status"] == "ok"
    assert not tools.get_handoff(session.root, session_key="missing")["ok"]


def test_handoff_focus_and_delta(session, cli_env, qc_chain):
    q = qc_chain
    key = "review-42"
    saved = checkpoints.save_checkpoint(
        session,
        CheckpointSpec(
            session_key=key,
            task="复核报告",
            run_ids=[q["cluster"]],
            next_steps=["核对输入"],
            completed_steps=["已登记"],
            evidence={"token": "unshared-secret"},
        ),
    )
    rev = session.revision
    checkpoints.save_checkpoint(
        session, CheckpointSpec(session_key="different", task="private-note")
    )
    plan = call(
        cli_env,
        "dependency",
        "revise",
        q["cluster"],
        "--add",
        q["qc"],
        "--reason",
        "sensitive-reason",
        "--prepare",
    )
    new = plans.apply_plan(session, plan["id"], digest=plan["digest"])["run_id"]
    write_file(session.root, "1.数据质控/4.Result/qc_v1.rds", "new input")
    before = session.revision
    report = call(cli_env, "handoff", "--session-key", key)
    assert report["checkpoint"]["id"] == saved["id"]
    assert report["checkpoint"]["next_steps"] == ["核对输入"]
    assert report["changes_since"]["revision"] == rev
    assert report["changes_since"]["actions"]["dependency_revised"] == 1
    assert report["focus"][0]["run_id"] == q["cluster"]
    assert report["focus"][0]["newer_run_id"] == new
    assert report["focus"][0]["file_impact"] == "downstream"
    path = "1.数据质控/4.Result/qc_v1.rds"
    assert report["focus"][0]["impact_path"] == path
    short = call(cli_env, "handoff", "--session-key", key, "--limit", "1")
    assert short["priorities"][0]["path"] == path
    assert "核对输入" in cli_env("handoff", "--session-key", key).stdout
    assert "unshared-secret" not in str(report) and "private-note" not in str(report)
    assert "sensitive-reason" not in str(report) and "resolution" not in str(report)
    assert tools.get_handoff(session.root, checkpoint_id=saved["id"])["data"] == report
    assert not tools.get_handoff(session.root, checkpoint_id=saved["id"], session_key=key)["ok"]
    assert session.revision == before


def test_handoff_limits_artifacts_and_invalid_runs(session, cli_env):
    n = make_node(session, "1.数据质控", "Step")
    ids = [make_run(session, n, outputs=[f"1.数据质控/out{i}.txt"]) for i in range(4)]
    artifact = session.repo.refs_of_run(ids[0])[0]
    checkpoints.save_checkpoint(
        session,
        CheckpointSpec(
            task="x" * 1000, run_ids=ids, artifact_ids=[artifact["id"]], open_errors=["error"] * 4
        ),
    )
    (session.root / artifact["relpath"]).unlink()
    with session.write() as tx:
        Repository(tx.conn).update_run(ids[0], validity="invalidated")
        session.event(tx, "synthetic")
    result = call(cli_env, "handoff", "--limit", "2")
    assert len(result["focus"]) == 2 and len(result["checkpoint"]["open_errors"]) == 2
    assert result["truncated"] and len(result["checkpoint"]["task"]) < 1000
    assert not result["focus"][0]["usable"]
    assert not result["artifacts"][0]["available"]
    assert cli_env("--json", "handoff", "--limit", "0").exit_code
