from __future__ import annotations

import pytest

from bioflow.core.errors import ConflictError, ValidationFailure
from bioflow.core.models import CheckpointSpec, FinishSpec, RunSpec
from bioflow.services import checkpoints, context, nodes, plans
from tests.conftest import make_node, write_file


@pytest.mark.parametrize("status, code", [("succeeded", 1), ("failed", 0)])
def test_finish_rejects_conflicting_exit_code(session, status, code):
    node = make_node(session, "1.数据质控", "QC")
    run = nodes.register_run(session, node, RunSpec())["run"]
    revision = session.revision
    with pytest.raises(ValidationFailure):
        nodes.finish_run(session, run["id"], FinishSpec(execution_status=status, exit_code=code))
    assert session.repo.run(run["id"])["execution_status"] == "registered"
    assert session.revision == revision


def test_register_and_finish_replay_with_stable_keys(session):
    node = make_node(session, "1.数据质控", "QC")
    spec = RunSpec(method="QC", idempotency_key="qc-start")
    run = nodes.register_run(session, node, spec)["run"]
    revision = session.revision
    replay = nodes.register_run(session, node, spec)
    assert replay["replayed"] is True
    assert replay["run"]["id"] == run["id"]
    assert session.revision == revision
    with pytest.raises(ConflictError):
        nodes.register_run(session, node, RunSpec(method="other", idempotency_key="qc-start"))
    assert nodes.register_run(
        session, node, RunSpec(method="QC", idempotency_key="qc-rerun")
    )["run"]["version"] == 2

    relpath = "1.数据质控/4.Result/qc.rds"
    write_file(session.root, relpath)
    finish = FinishSpec(idempotency_key="qc-finish", exit_code=0, outputs=[{"relpath": relpath}])
    result = nodes.finish_run(session, run["id"], finish)
    revision = session.revision
    replay = nodes.finish_run(session, run["id"], finish)
    assert replay["replayed"] is True
    assert replay["outputs"] == result["outputs"]
    assert session.revision == revision
    assert [event["action"] for event in session.repo.events(target_id=run["id"])].count(
        "run_finished"
    ) == 1
    with pytest.raises(ConflictError):
        nodes.finish_run(session, run["id"], FinishSpec(idempotency_key="qc-finish", exit_code=0))

    prepared = nodes.invalidate_run(session, run["id"], "obsolete QC")["plan"]
    plans.apply_plan(session, prepared["id"], digest=prepared["digest"])
    assert nodes.finish_run(session, run["id"], finish)["run"]["validity"] == "invalidated"


def test_context_reports_no_match_and_reads_review_status(session, qc_chain):
    result = context.get_context(session, query="unique-no-match-d91fec")
    assert result["current_runs"] == []
    assert result["current_artifacts"] == []
    assert any(warning["code"] == "no_matches" for warning in result["warnings"])
    result = context.get_context(session, query="deg_v1.csv", review_status="exploratory")
    assert result["current_runs"][0]["run_id"] == qc_chain["deg"]
    assert result["current_runs"][0]["validation_status"] == "unverified"
    assert any(
        artifact["producing_run_id"] == qc_chain["deg"]
        and artifact["relpath"].endswith("deg_v1.csv")
        for artifact in result["current_artifacts"]
    )
    assert context.get_context(session, query="deg_v1.csv", review_status="accepted")["current_runs"] == []


def test_context_and_checkpoint_are_scoped_to_the_requested_task(session, qc_chain):
    qc = session.repo.module_by_relpath("1.数据质控")["id"]
    clustering = session.repo.module_by_relpath("2.细胞聚类")["id"]
    artifact = next(a for a in session.repo.refs_of_run(qc_chain["qc"]) if a["ref_role"] == "output")
    first = checkpoints.save_checkpoint(
        session,
        CheckpointSpec(
            session_key="qc", task="Check QC", module_id=qc,
            run_ids=[qc_chain["qc"]], artifact_ids=[artifact["id"]],
            completed_steps=["QC"], next_steps=["Compare QC"], open_errors=["Pending review"],
        ),
    )
    checkpoints.save_checkpoint(
        session, CheckpointSpec(session_key="clustering", task="Review clustering", module_id=clustering),
    )
    assert context.get_context(session, module_id=qc)["checkpoint"]["id"] == first["id"]
    assert context.get_context(session, module_id=qc, session_key="clustering")["checkpoint"] is None

    write_file(session.root, artifact["relpath"], "modified after registration")
    result = context.get_context(session, module_id=qc, query="QC")
    assert all(entry["artifact_id"] != artifact["id"] for entry in result["current_artifacts"])
    assert any(
        entry["artifact_id"] == artifact["id"] and entry["unavailable_reason"] == "fingerprint_changed"
        for entry in result["unavailable_artifacts"]
    )
    (session.root / artifact["relpath"]).unlink()
    view = checkpoints.show_checkpoint(session, session_key="qc")
    assert view["task"]["next_steps"] == ["Compare QC"]
    assert view["artifacts"][0]["exists"] is False
    assert view["warnings"]
