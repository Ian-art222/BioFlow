import json

import pytest

from bioflow.core.errors import ConflictError, SafetyError
from bioflow.services import plans
from tests.conftest import make_node, make_run


def call(cli, *args):
    r = cli("--json", *args)
    assert r.exit_code == 0, r.stdout
    return json.loads(r.stdout)["data"]


def test_dependency_replacement_and_restore(cli_env, session, qc_chain):
    q = qc_chain
    source = q["cluster"]
    old = session.repo.run(source)
    parent = q["qc"]
    rev = session.revision
    args = (
        "dependency",
        "revise",
        source,
        "--remove",
        q["harmony"],
        "--add",
        parent,
        "--reason",
        "核对输入登记",
    )
    report = call(cli_env, *args)
    assert report["next_version"] == 2
    assert set(report["downstream_ids"]) == {q["annotation"], q["deg"]}
    assert session.revision == rev
    plan = call(cli_env, *args, "--prepare")
    with pytest.raises(SafetyError):
        plans.approve_plan(session, plan["id"])
    with pytest.raises(SafetyError):
        plans.apply_plan(session, plan["id"])
    result = call(cli_env, "plan", "apply", plan["id"], "--digest", plan["digest"])
    new = result["run_id"]
    assert session.repo.run(source) == old
    assert session.repo.dependencies_of(source)[0]["parent_run_id"] == q["harmony"]
    assert session.repo.dependencies_of(new)[0]["parent_run_id"] == parent
    assert session.repo.dependencies_of(q["deg"])[0]["parent_run_id"] == source
    assert not session.repo.dependents_of(new)
    run = session.repo.run(new)
    assert run["version"] == 2 and run["params"] == old["params"]
    assert run["execution_status"] == run["validity"] == "unknown"
    assert run["validation_status"] == "unverified" and run["review_status"] == "exploratory"
    assert not run["input_complete"] and not run["started_at"] and not run["ended_at"]
    assert "exit_code" not in run["evidence"]
    assert [(r["ref_role"], r["producing_run_id"]) for r in session.repo.refs_of_run(new)] == [
        ("input", parent)
    ]
    assert session.repo.events(target_id=new)[0]["reason"] == "核对输入登记"
    history = call(cli_env, "dependency", "history", source)
    assert [v["version"] for v in history["versions"]] == [1, 2]
    assert history["versions"][1]["source_run_id"] == source
    assert history["versions"][1]["added"] == [parent]
    assert history["versions"][1]["removed"] == [q["harmony"]]
    restore = call(
        cli_env,
        "dependency",
        "revise",
        new,
        "--from-version",
        "1",
        "--reason",
        "恢复原依赖",
        "--prepare",
    )
    back = plans.apply_plan(session, restore["id"], digest=restore["digest"])["run_id"]
    assert session.repo.run(back)["version"] == 3
    assert session.repo.dependencies_of(back)[0]["parent_run_id"] == q["harmony"]
    assert session.repo.dependencies_of(new)[0]["parent_run_id"] == parent


@pytest.mark.parametrize(
    "option,key",
    [("--add", "cluster"), ("--add", "annotation"), ("--remove", "qc"), ("--add", "harmony")],
)
def test_invalid_edits(cli_env, session, qc_chain, option, key):
    rev = session.revision
    res = cli_env(
        "--json",
        "dependency",
        "revise",
        qc_chain["cluster"],
        option,
        qc_chain[key],
        "--reason",
        "test",
        "--prepare",
    )
    assert res.exit_code in (2, 4, 5)
    assert not json.loads(res.stdout)["ok"]
    assert session.revision == rev


def test_stale_and_replay(cli_env, session, qc_chain):
    args = (
        "dependency",
        "revise",
        qc_chain["harmony"],
        "--remove",
        qc_chain["qc"],
        "--reason",
        "test",
        "--prepare",
    )
    plan = call(cli_env, *args)
    make_node(session, "1.数据质控", "different")
    with pytest.raises(ConflictError):
        plans.apply_plan(session, plan["id"], digest=plan["digest"])
    plan = call(cli_env, *args)
    result = plans.apply_plan(session, plan["id"], digest=plan["digest"])
    with pytest.raises(ConflictError):
        plans.apply_plan(session, plan["id"], digest=plan["digest"])
    assert session.repo.run(result["run_id"])["version"] == 2


def test_multi_input_refs(cli_env, session, qc_chain):
    n = make_node(session, "1.数据质控", "Join")
    rid = make_run(
        session,
        n,
        inputs=[qc_chain["harmony"], qc_chain["cluster"]],
        script="1.数据质控/analyze.py",
    )
    old = {
        r["id"]
        for r in session.repo.refs_of_run(rid)
        if r["producing_run_id"] != qc_chain["harmony"]
    }
    plan = call(
        cli_env,
        "dependency",
        "revise",
        rid,
        "--remove",
        qc_chain["harmony"],
        "--reason",
        "test",
        "--prepare",
    )
    result = plans.apply_plan(session, plan["id"], digest=plan["digest"])
    assert {r["id"] for r in session.repo.refs_of_run(result["run_id"])} == old


def test_human_review_and_reason(cli_env, session, qc_chain):
    source = qc_chain["cluster"]
    args = ("dependency", "revise", source, "--add", qc_chain["qc"], "--reason", "补充遗漏")
    preview = cli_env(*args)
    assert preview.exit_code == 0 and "v2" in preview.stdout and "QC" in preview.stdout
    assert "harmony_v1.rds" in preview.stdout
    plan = call(cli_env, *args, "--prepare")
    result = plans.apply_plan(session, plan["id"], digest=plan["digest"])
    history = cli_env("dependency", "history", result["run_id"])
    assert "补充遗漏" in history.stdout and "v2" in history.stdout


def test_revise_rollback(cli_env, session, qc_chain, monkeypatch):
    from bioflow.storage.repositories import Repository

    plan = call(
        cli_env,
        "dependency",
        "revise",
        qc_chain["cluster"],
        "--add",
        qc_chain["qc"],
        "--reason",
        "补充遗漏",
        "--prepare",
    )

    def abort(*args, **kwargs):
        raise ConflictError("synthetic error")

    monkeypatch.setattr(Repository, "add_dependency", abort)
    rev = session.revision
    with pytest.raises(ConflictError):
        plans.apply_plan(session, plan["id"], digest=plan["digest"])
    assert session.repo.max_version(qc_chain["node_cluster"]) == 1
    assert session.repo.plan(plan["id"])["status"] == "prepared" and session.revision == rev
