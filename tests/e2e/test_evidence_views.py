"""One changed file, the same eligibility in every full view."""

from bioflow.core.models import CheckpointSpec
from bioflow.mcp import tools
from bioflow.services import checkpoints, nodes
from bioflow.storage.repositories import Repository
from tests.conftest import make_node, make_run
from tests.e2e.test_dependency_versions import call
from tests.e2e.test_html_graph import extract


def test_live_eligibility_after_checkpoint(session, cli_env):
    rel = "1.数据质控/registered.tsv"
    rid = make_run(session, make_node(session, "1.数据质控", "source"), outputs=[rel])
    saved = checkpoints.save_checkpoint(session, CheckpointSpec(task="复核", run_ids=[rid]))
    initial = tools.inspect_node(session.root, rid)["data"]["eligibility"]
    assert initial["reusable"]
    revision = session.revision
    (session.root / rel).write_text("replacement")
    expected = call(cli_env, "run", "inspect", rid)["eligibility"]
    assert not expected["reusable"] and "fingerprint_changed" in expected["reasons"]["reusable"]
    assert tools.inspect_node(session.root, rid)["data"]["eligibility"] == expected
    assert tools.get_context(session.root)["data"]["current_runs"][0]["eligibility"] == expected
    assert call(cli_env, "context")["current_runs"][0]["eligibility"] == expected
    focus = tools.get_handoff(session.root, checkpoint_id=saved["id"])["data"]["focus"][0]
    assert focus["eligibility"] == expected and focus["needs_review"]
    resume = checkpoints.resume_session(session, session_key="default")
    assert resume["runs"][0]["eligibility"] == expected and resume["warnings"]
    show = checkpoints.show_checkpoint(session, checkpoint_id=saved["id"])
    assert show["runs"][0]["eligibility"] == expected and show["warnings"]
    memory = checkpoints.resume_session(session, session_key="default", detail="memory")
    assert memory["runs"][0]["review_reasons"] == expected["reasons"]["reusable"]
    snapshot = extract(cli_env("dashboard", "--format", "html").stdout)
    assert snapshot["runs"][0]["eligibility"] == expected
    assert session.revision == revision


def test_read_legacy_metadata(session):
    rid = make_run(session, make_node(session, "1.数据质控", "legacy"), outputs=["1.数据质控/old"])
    ref = session.repo.refs_of_run(rid)[0]
    weak = {k: ref["fingerprint"][k] for k in ("size", "mtime_ns")}
    with session.write() as tx:
        Repository(tx.conn).update_artifact(ref["id"], fingerprint=weak)
        session.event(tx, "fixture_legacy", target_id=ref["id"])
    result = nodes.inspect_run(session, rid)["eligibility"]
    assert "partial_metadata" in result["reasons"]["formal_evidence"]
    assert session.repo.artifact(ref["id"])["fingerprint"] == weak


def test_artifact_only_checkpoint_flags_stale_producer(session):
    from tests.conftest import write_file

    path = "1.数据质控/script.R"
    script = write_file(session.root, path, "v1")
    rid = make_run(
        session,
        make_node(session, "1.数据质控", "source"),
        script=path,
        outputs=["1.数据质控/data.tsv"],
    )
    output = next(a for a in session.repo.refs_of_run(rid) if a["ref_role"] == "output")
    saved = checkpoints.save_checkpoint(
        session, CheckpointSpec(task="只引用输出", artifact_ids=[output["id"]])
    )
    script.write_text("version 2")
    full = checkpoints.resume_session(session, session_key="default")
    assert full["warnings"]
    for view in (
        full,
        checkpoints.show_checkpoint(session, checkpoint_id=saved["id"]),
        checkpoints.resume_session(session, session_key="default", detail="memory"),
        tools.get_handoff(session.root, checkpoint_id=saved["id"])["data"],
    ):
        item = view["artifacts"][0]
        assert item["available"]
        assert "script_version_unproven" in item["review_reasons"]
