import json

import pytest

from bioflow.core.errors import BioFlowError
from bioflow.core.ids import canonical_json
from bioflow.core.models import CheckpointSpec
from bioflow.mcp import tools
from bioflow.services import checkpoints, context_delta, index
from bioflow.storage.repositories import Repository


def request(session, **opts):
    result = tools.get_context(session.root, **{"detail": "compact", "session_key": "task", **opts})
    assert result["ok"], result
    return result["data"]


def test_rank_reuse_tracks_storage_and_live_disk(session, qc_chain, monkeypatch):
    calls = []
    original = Repository.context_candidates

    def observe(self, *args, **kwargs):
        calls.append(args)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Repository, "context_candidates", observe)
    opts = {"query": "deg_v1.csv"}
    first = request(session, **opts, since="start")
    again = request(session, **opts, since=first["token"])
    assert again["kind"] == "unchanged" and len(calls) == 1
    (session.root / "2.细胞聚类/4.Result/deg_v1.csv").write_text("changed synthetic file")
    changed = request(session, **opts, since=first["token"])
    assert "fingerprint_changed" in canonical_json(changed) and len(calls) == 1
    rev = session.revision
    index.rebuild(session)
    assert session.revision == rev
    request(session, **opts)
    assert len(calls) == 2
    with session.write() as tx:
        Repository(tx.conn).update_run(qc_chain["deg"], review_status="rejected")
        session.event(tx, "synthetic")
    assert not request(session, **opts)["current_runs"]
    assert len(calls) == 3


def test_rank_does_not_cross_scope(session, qc_chain, monkeypatch):
    calls = []
    original = Repository.context_candidates

    def count(self, *args, **kwargs):
        calls.append(args)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Repository, "context_candidates", count)
    first = request(session, top_k=1)
    assert request(session, top_k=1) == first
    second = request(session, top_k=1, cursor=first["next_cursor"])
    assert second["current_runs"] != first["current_runs"]
    request(session, query="QC")
    request(session, review_status="accepted")
    request(session, include_history=True)
    assert len(calls) == 5


def test_cross_session_baseline_is_scoped_and_private(session, qc_chain, monkeypatch):
    first = request(session, since="start")
    key = first["token"]
    spec = {"task": "handoff", "session_key": "task", "run_ids": [qc_chain["qc"]]}
    before = session.revision
    for altered in ({"session_key": "other"}, {"module_id": session.repo.modules()[0]["id"]}):
        with pytest.raises(BioFlowError):
            checkpoints.save_checkpoint(session, CheckpointSpec.model_validate({**spec, **altered}), context_token=key)
    with pytest.raises(BioFlowError):
        checkpoints.save_checkpoint(session, CheckpointSpec.model_validate(spec), context_token="bad")
    assert session.revision == before
    saved = checkpoints.save_checkpoint(session, CheckpointSpec.model_validate(spec), context_token=key)
    assert saved["task"]["context_token"] == key
    assert "_context_marks" not in str(saved)
    cp = tools.get_handoff(session.root, session_key="task")["data"]["checkpoint"]
    assert cp["context_token"] == key
    assert "_context_marks" not in str(tools.get_checkpoint(session.root, session_key="task"))
    raw = session.db.connection.execute(
        "SELECT task_json FROM checkpoints WHERE id=?", (saved["id"],)
    ).fetchone()[0]
    marks = json.loads(raw)["_context_marks"]
    assert ".csv" not in str(marks) and "min_cells" not in str(marks)
    monkeypatch.setattr(context_delta, "baselines", context_delta.Baselines())
    after = session.revision
    delta = request(session, since=key)
    assert delta["kind"] == "delta" and delta["set"]["checkpoint"]["id"] == saved["id"]
    assert "current_runs" not in str(delta)
    assert request(session, since="checkpoint") == delta
    for override in (
        {"session_key": None},
        {"session_key": "other"},
        {"detail": "index"},
        {"query": "new"},
    ):
        assert not tools.get_context(
            session.root,
            since="checkpoint",
            **{"detail": "compact", "session_key": "task", **override},
        )["ok"]
    assert after == session.revision


def test_context_reuse_requires_explicit_key(session, qc_chain):
    key = request(session, session_key=None, since="start")["token"]
    with pytest.raises(BioFlowError):
        checkpoints.save_checkpoint(session, CheckpointSpec.model_validate({"task": "t"}), context_token=key)
    assert not tools.get_context(session.root, session_key="task", since="checkpoint")["ok"]


def test_corrupt_checkpoint_marks_ask_for_fresh_snapshot(session, qc_chain):
    token = request(session, since="start")["token"]
    cp = checkpoints.save_checkpoint(session, CheckpointSpec(task="demo", session_key="task"), context_token=token)
    with session.write() as tx:
        task = {**cp["task"], "_context_marks": "{"}
        tx.conn.execute(
            "UPDATE checkpoints SET task_json=? WHERE id=?", (json.dumps(task), cp["id"])
        )
        session.event(tx, "synthetic")
    response = tools.get_context(
        session.root, detail="compact", session_key="task", since="checkpoint"
    )
    assert response["error"]["code"] == "usage_error" and "start" in response["error"]["message"]
    assert request(session, since="start")["kind"] == "snapshot"


def test_uncommitted_ranks_are_not_reused(session, qc_chain):
    import pytest

    from bioflow.services.context import get_context

    before = get_context(session, query="deg_v1.csv")
    assert before["current_runs"]
    with pytest.raises(RuntimeError):
        with session.write() as tx:
            Repository(tx.conn).update_run(qc_chain["deg"], review_status="rejected")
            session.event(tx, "synthetic")
            assert not get_context(session, query="deg_v1.csv")["current_runs"]
            raise RuntimeError("rollback")
    assert get_context(session, query="deg_v1.csv") == before
