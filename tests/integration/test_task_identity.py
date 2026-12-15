import json

import pytest

from bioflow.core.errors import ConflictError, NotFoundError
from bioflow.core.models import CheckpointSpec
from bioflow.mcp import tools
from bioflow.services import checkpoints


def save(s, title="核对", **options):
    return checkpoints.save_checkpoint(s, CheckpointSpec(task=title, **options))


def memory(s, task_id, key="default"):
    return checkpoints.resume_session(s, session_key=key, task_id=task_id, detail="memory")


def test_interleaved_tasks_and_rename(session, cli_env):
    a, b = [save(session, task_action="create", completed_steps=[text]) for text in ("A", "B")]
    aid, bid = [r["task"]["task_id"] for r in (a, b)]
    assert aid != bid and a["task"]["step_id"] != b["task"]["step_id"]
    revision = session.revision
    with pytest.raises(ConflictError) as conflict:
        save(session)
    assert {c["task_id"] for c in conflict.value.details["candidates"]} == {aid, bid}
    assert session.revision == revision
    later = save(session, "新名字", task_id=aid, task_action="rename", next_steps=["review"])
    assert later["supersedes_id"] == a["id"]
    assert later["task"]["step_id"] == a["task"]["step_id"]
    save(session, task_id=bid, completed_steps=["second"])
    assert memory(session, aid)["prior_completed"] == ["A"]
    assert memory(session, bid)["prior_completed"] == ["B"]
    cli = cli_env("--json", "checkpoint", "memory", "--session-key", "default", "--task-id", aid)
    assert json.loads(cli.stdout)["data"]["task"] == "新名字"
    assert (
        tools.get_checkpoint(session.root, task_id=aid)["data"]["checkpoint"]["id"] == later["id"]
    )
    assert tools.resume_session(session.root, "default", task_id=aid)["data"]["task_id"] == aid


def test_reopen_replace_and_scope(session):
    module = session.repo.modules()[0]["id"]
    a = save(session, task_action="create", module_id=module, step_id="s1")
    aid = a["task"]["task_id"]
    with pytest.raises(ConflictError):
        save(session, task_id=aid)
    with pytest.raises(NotFoundError):
        save(session, task_id="unknown")
    save(session, task_id=aid, task_action="complete", module_id=module, completed_steps=["done"])
    with pytest.raises(ConflictError):
        save(session, task_id=aid, module_id=module)
    save(
        session,
        task_id=aid,
        task_action="reopen",
        module_id=module,
        session_key="week2",
        next_steps=["redo"],
    )
    restored = memory(session, aid, "week2")
    assert restored["task_status"] == "open" and not restored["prior_completed"]
    assert restored["step_id"] == "s1"
    new = save(session, "明确替代", task_action="replace", task_id=aid, module_id=module)
    assert new["task"]["replaces_task_id"] == aid and new["task"]["task_id"] != aid
    with pytest.raises(ConflictError):
        save(session, task_id=aid, module_id=module)
    assert checkpoints.show_checkpoint(session, checkpoint_id=a["id"])["task"]["task_id"] == aid


def test_historical_name_lists_candidates_without_writing(session):
    ids = {save(session, session_key=key)["id"] for key in ("x", "y")}
    rev = session.revision
    view = checkpoints.show_checkpoint(session, task_name="核对")
    assert {i["checkpoint_id"] for i in view["candidates"]} == ids
    assert all(i["task_id"] is None for i in view["candidates"])
    assert session.revision == rev


def test_step_boundaries_and_superseded_task(session):
    a = save(session, task_action="create", step_id="draft", completed_steps=["old"])
    tid = a["task"]["task_id"]
    save(session, task_id=tid, step_id="check", next_steps=["check files"])
    assert not memory(session, tid)["prior_completed"]
    save(session, "other")
    with pytest.raises(ConflictError):
        save(session)
    save(session, "replacement", task_id=tid, task_action="replace")
    with pytest.raises(ConflictError, match="替代"):
        memory(session, tid)
