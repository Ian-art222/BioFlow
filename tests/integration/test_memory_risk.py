import pytest

from bioflow.core.errors import UsageError
from bioflow.core.ids import canonical_json
from bioflow.core.models import CheckpointSpec
from bioflow.services import checkpoints
from bioflow.storage.repositories import Repository
from tests.conftest import make_node, make_run


def read(session, budget, compact=False):
    return checkpoints.resume_session(
        session, session_key="default", detail="memory", compact_runs=compact, max_chars=budget
    )


def test_scan_before_window_and_budget(session):
    node = make_node(session, "1.数据质控", "versions")
    runs = [make_run(session, node, outputs=[f"1.数据质控/{i}.txt"]) for i in range(100)]
    artifacts = [session.repo.refs_of_run(r)[0]["id"] for r in runs]
    cp = checkpoints.save_checkpoint(
        session, CheckpointSpec(task="versions", run_ids=runs, next_steps=["verify"])
    )
    for idx in (12, 99):
        with session.write() as tx:
            Repository(tx.conn).update_run(runs[idx], validity="invalidated")
            session.event(tx, "synthetic")
        rev = session.revision
        for compact in (True, False):
            small = read(session, 550, compact)
            assert small["checkpoint_id"] == cp["id"]
            assert small["risk"]["run_id"] == runs[idx]
            assert small["risk"]["count"] == 1
            assert small["unchecked"] == 0 and "checkpoint show" in small["lookup"]
            assert len(canonical_json(small)) <= 550
            page = read(session, 1300, compact)
            assert page["runs"][0]["run_id"] == runs[idx]
            assert not page["runs"][0]["usable"] and page["next_steps"] == ["verify"]
            assert len(page["runs"]) + page["omitted"]["runs"] == 100
        assert rev == session.revision
        with session.write() as tx:
            Repository(tx.conn).update_run(runs[idx], validity="valid")
            session.event(tx, "synthetic")

    checkpoints.save_checkpoint(session, CheckpointSpec(task="files", artifact_ids=artifacts))
    (session.root / "1.数据质控/99.txt").unlink()
    data = read(session, 850)
    assert data["risk"]["artifact_id"] == artifacts[-1]
    assert data["artifacts"][0]["artifact_id"] == artifacts[-1]
    assert not data["artifacts"][0]["available"]
    assert data["risk"]["count"] == 1


def test_review_risk_precedes_usable_and_missing_records_count(session):
    node = make_node(session, "1.数据质控", "trial")
    runs = [make_run(session, node, outputs=[f"1.数据质控/{i}.txt"]) for i in range(2)]
    cp = checkpoints.save_checkpoint(session, CheckpointSpec(task="check", run_ids=runs))
    (session.root / "1.数据质控/1.txt").unlink()
    data = read(session, 1200)
    assert data["runs"][0]["run_id"] == runs[1] and data["runs"][0]["review_reasons"]
    with pytest.raises(UsageError, match="max_chars"):
        read(session, 20)
    with session.write() as tx:
        tx.conn.execute(
            "UPDATE checkpoints SET task_json=? WHERE id=?",
            (canonical_json({**cp["task"], "artifact_ids": ["missing"]}), cp["id"]),
        )
        session.event(tx, "synthetic")
    data = read(session, 700)
    assert data["unchecked"] == 1 and data["risk"]["count"] == 2
    assert data["risk"]["artifact_id"] == "missing"


def test_long_reason_does_not_hide_choice_or_next_step(session):
    from bioflow.core.models import DecisionSpec
    from bioflow.services import decisions

    run = make_run(session, make_node(session, "1.数据质控", "chosen"))
    cp = checkpoints.save_checkpoint(
        session, CheckpointSpec(task="rollback", task_action="create", next_steps=["inspect"])
    )
    proposal = decisions.propose(
        session, DecisionSpec(task_id=cp["task"]["task_id"], run_id=run, reason="x" * 2000)
    )
    decisions.review(session, proposal["id"], accept=True, confirm=lambda _: True)
    data = read(session, 1100)
    assert data["truncated"] and data["decision"]["run_id"] == run
    assert data["next_steps"] == ["inspect"] and "decision show" in data["lookup"]
    assert len(canonical_json(data)) <= 1100
