import json

import pytest
from pydantic import ValidationError

from bioflow.core.errors import ConflictError, SafetyError
from bioflow.core.models import CheckpointSpec, DecisionSpec
from bioflow.runtime import Session
from bioflow.services import checkpoints, decisions
from tests.conftest import make_node, make_run


@pytest.fixture
def choices(session):
    tid = checkpoints.save_checkpoint(session, CheckpointSpec(task="choice", task_action="create"))[
        "task"
    ]["task_id"]
    node = make_node(session, "1.数据质控", "trial")
    runs = [make_run(session, node, outputs=[f"1.数据质控/{v}.txt"]) for v in (1, 2, 3)]
    return tid, runs


def proposal(session, choices, idx, reason, previous=None):
    tid, runs = choices
    return decisions.propose(
        session,
        DecisionSpec(
            task_id=tid,
            run_id=runs[idx],
            reason=reason,
            alternatives=[r for r in runs if r != runs[idx]],
            supersedes_id=previous,
        ),
    )


def test_explicit_rollback_and_live_risk(session, choices, cli_env):
    tid, runs = choices
    previous = None
    for idx, reason in [
        (1, "v1 needs checking"),
        (2, "v2 sample mismatch"),
        (0, "v3 excluded controls"),
    ]:
        p = proposal(session, choices, idx, reason, previous)
        assert p["review_status"] == "exploratory"
        current = decisions.history(session, tid)["current"]
        assert (current["id"] if current else None) == previous
        reviewed = decisions.review(
            session, p["id"], accept=True, confirm=lambda row, key=p["id"]: row["id"] == key
        )
        assert reviewed["reviewer"] == session.actor and reviewed["reviewed_at"]
        previous = p["id"]
    output = json.loads(cli_env("--json", "decision", "show", "--task-id", tid).stdout)["data"]
    assert output["current"]["run_id"] == runs[0]
    assert (
        output["current"]["version"] == 1 and output["current"]["reason"] == "v3 excluded controls"
    )
    assert [r["version"] for r in output["history"]] == [3, 2]
    assert output["history"][0]["reason"] == "v2 sample mismatch"
    with Session.open(project=session.root, read_only=True) as reader:
        for detail in ("full", "memory"):
            data = checkpoints.resume_session(
                reader, session_key="default", task_id=tid, detail=detail
            )
            assert (
                data["decision"]["run_id"] == runs[0]
                and data["decision"]["reason"] == "v3 excluded controls"
            )
    (session.root / "1.数据质控/1.txt").unlink()
    state = decisions.history(session, tid)
    assert state["current"] is None and state["needs_review"]
    assert len(state["history"]) == 3


def test_review_requires_human_and_current_predecessor(session, choices, cli_env):
    tid, runs = choices
    with pytest.raises(ValidationError):
        DecisionSpec(task_id=tid, run_id=runs[0], reason="bad", review_status="accepted")
    a = proposal(session, choices, 0, "one")
    b = proposal(session, choices, 1, "two")
    rev = session.revision
    with Session.open(project=session.root, interface="mcp") as client, pytest.raises(SafetyError):
        decisions.review(client, a["id"], accept=True, confirm=lambda _: True)
    with pytest.raises(SafetyError):
        decisions.review(session, a["id"], accept=True, confirm=lambda _: False)
    assert cli_env("--json", "decision", "review", a["id"], "--accept").exit_code == 5
    assert session.revision == rev
    decisions.review(session, a["id"], accept=True, confirm=lambda _: True)
    with pytest.raises(ConflictError):
        decisions.review(session, b["id"], accept=True, confirm=lambda _: True)
    with pytest.raises(ConflictError):
        decisions.review(session, a["id"], accept=True, confirm=lambda _: True)
    c = proposal(session, choices, 1, "three", a["id"])
    decisions.review(session, c["id"], accept=False, confirm=lambda _: True)
    assert decisions.history(session, tid)["current"]["id"] == a["id"]
    assert session.repo.run(runs[0])["review_status"] == "exploratory"


def test_review_rechecks_after_prompt_and_reopen(session, choices):
    tid, runs = choices
    p = proposal(session, choices, 0, "keep the controls")

    def change_output(_):
        (session.root / "1.数据质控/1.txt").write_text("different")
        return True

    rev = session.revision
    with pytest.raises(ConflictError):
        decisions.review(session, p["id"], accept=True, confirm=change_output)
    assert session.revision == rev
    assert decisions.history(session, tid)["proposals"] == [p]
    accepted = proposal(session, choices, 2, "complete")
    decisions.review(session, accepted["id"], accept=True, confirm=lambda _: True)
    for action in ("complete", "reopen"):
        checkpoints.save_checkpoint(
            session, CheckpointSpec(task="choice", task_id=tid, task_action=action)
        )
    data = decisions.history(session, tid)
    assert data["current"] is None
    assert data["history"][0]["run_id"] == runs[2]
    assert not data["proposals"]
    assert data["history"][1]["id"] == p["id"]
    with pytest.raises(ConflictError):
        decisions.review(session, p["id"], accept=True, confirm=lambda _: True)


def test_reason_required(session, choices):
    with pytest.raises(ValidationError):
        proposal(session, choices, 0, "  \t")
