import json

import pytest

from bioflow.core.ids import canonical_json
from bioflow.core.models import CheckpointSpec
from bioflow.mcp import tools
from bioflow.services import checkpoints
from bioflow.storage.repositories import Repository


def save(session, **kwargs):
    return checkpoints.save_checkpoint(
        session, CheckpointSpec(**{"task": "review", "session_key": "daily", **kwargs})
    )


def memory(session, **kw):
    return tools.resume_session(session.root, "daily", detail="memory", **kw)["data"]


def test_memory_reuses_only_prior_completed_for_same_task(session, live_chain, cli_env):
    save(session, task="unrelated", completed_steps=["secret"])
    save(session, completed_steps=["done", "old"], next_steps=["obsolete"], open_errors=["fixed"])
    save(session, session_key="other", completed_steps=["private"])
    saved = save(
        session,
        completed_steps=[" done ", "done"],
        next_steps=["later", "later"],
        open_errors=["current"],
        run_ids=[live_chain["qc"]] * 2,
        evidence={"irrelevant": "x" * 10000},
    )
    result = memory(session)
    assert result["checkpoint_id"] == saved["id"] and result["status"] == "unconfirmed"
    assert result["completed_steps"] == ["done"] and result["prior_completed"] == ["old"]
    assert result["open_errors"] == ["current"] and result["next_steps"] == ["later"]
    assert not any(
        x in str(result) for x in ("secret", "private", "obsolete", "fixed", "irrelevant")
    )
    assert len(result["runs"]) == 1 and "parameters" not in result["runs"][0]
    assert result["runs"][0]["usable"]
    full = tools.resume_session(session.root, "daily")["data"]
    assert "parameters" in full["runs"][0]
    cli = cli_env("--json", "checkpoint", "memory", "--session-key", "daily")
    assert json.loads(cli.stdout)["data"]["checkpoint_id"] == saved["id"]
    save(session, module_id=session.repo.modules()[0]["id"])
    assert not memory(session).get("prior_completed")


def test_memory_budget_and_live_invalidations(session, qc_chain, monkeypatch):
    rid = qc_chain["qc"]
    save(
        session,
        run_ids=[rid],
        completed_steps=[f"step{i}" + "a" * 300 for i in range(100)],
        open_errors=["urgent"],
        next_steps=["inspect"],
    )
    monkeypatch.setattr(Repository, "refs_of_run", lambda *a: pytest.fail("unexpected expansion"))
    data = memory(session, max_chars=1100)
    assert len(canonical_json(data)) <= 1100 and data["truncated"]
    assert data["open_errors"] == ["urgent"] and data["next_steps"] == ["inspect"]
    first = memory(session, since="start")
    assert memory(session, since=first["token"])["kind"] == "unchanged"
    with session.write() as tx:
        Repository(tx.conn).update_run(rid, validity="invalidated")
        session.event(tx, "synthetic")
    assert not memory(session)["runs"][0]["usable"]
    assert memory(session, since=first["token"])["kind"] != "unchanged"
    assert not tools.resume_session(session.root, "daily", detail="memory", max_chars=5)["ok"]


def test_memory_artifact_status_and_scope(session, qc_chain):
    aid = next(
        a["id"] for a in session.repo.refs_of_run(qc_chain["deg"]) if a["ref_role"] == "output"
    )
    save(session, artifact_ids=[aid])
    first = memory(session, since="start")
    assert first["context"]["artifacts"][0]["available"]
    (session.root / "2.细胞聚类/4.Result/deg_v1.csv").unlink()
    assert not memory(session)["artifacts"][0]["available"]
    assert memory(session, since=first["token"])["kind"] != "unchanged"
    save(session, session_key="other")
    assert not tools.resume_session(session.root, "other", detail="memory", since=first["token"])[
        "ok"
    ]


def test_memory_history_is_bounded_and_current_task_wins(session):
    for i in range(10):
        save(session, completed_steps=["reopened", f"old-{i}"])
    save(session, next_steps=["reopened"])
    data = memory(session)
    assert data["history_limited"]
    assert data["prior_completed"] == [f"old-{i}" for i in range(9, 2, -1)]
    assert data["next_steps"] == ["reopened"]


def test_reopened_work_cannot_return_as_completed_from_history_or_archive(session):
    save(session, completed_steps=["review", "blocked", "kept"])
    for _ in range(9):
        save(session)
    save(
        session,
        completed_steps=[" review ", "blocked"],
        open_errors=["blocked"],
        next_steps=["review"],
    )
    assert not memory(session)["completed_steps"]
    # Audit data stays intact, including the contradictory source fields.
    assert session.repo.latest_checkpoint("daily")["task"]["completed_steps"] == [
        "review",
        "blocked",
    ]
    for _ in range(10):
        save(session)
        projection = memory(session, max_chars=3000)
        assert projection["prior_completed"] + projection["archived_completed"] == ["kept"]
    save(session, completed_steps=["review"])
    assert memory(session)["completed_steps"] == ["review"]


def test_session_comparison_does_not_suppress_newly_finished_work(session):
    save(session, session_key="other", completed_steps=["review"])
    save(session, session_key="other", next_steps=["review"])
    save(session, completed_steps=["review"])
    view = memory(session, compare_session="other")
    assert view["completed_steps"] == ["review"] and view["overlap"] == 0
