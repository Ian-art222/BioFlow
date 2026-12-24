import json

import pytest

from bioflow.core.errors import UsageError
from bioflow.core.ids import canonical_json
from bioflow.mcp import tools
from bioflow.services import context, token_usage, warm_cache
from tests.conftest import make_node, make_run
from tests.integration.test_task_memory import memory, save
from tests.integration.test_token_usage import A, B


def test_hooks_private_idempotent_and_scoped(session):
    from bioflow.services.hooks import dispatch

    save(session, evidence={"token_usage": A})
    rev = session.revision
    row = {"type": "response.completed", "response": {**A, "output": "private body"}}
    assert dispatch(session, row, session_key="daily")["recorded"]
    assert not dispatch(session, row, session_key="daily")["recorded"]
    with pytest.raises(UsageError):
        dispatch(session, {**B, "id": "one"}, session_key="daily")
    assert session.revision == rev
    last = session.repo.events(limit=1)[0]
    assert "private body" not in str(last) and '"one"' not in json.dumps(last)
    msg = {
        "type": "message",
        "id": "msg",
        "model": "claude",
        "usage": {
            "input_tokens": 20,
            "cache_read_input_tokens": 80,
            "cache_creation_input_tokens": 10,
            "output_tokens": 12,
        },
    }
    dispatch(session, msg, session_key="daily")
    data = tools.resume_session(session.root, "daily", detail="usage")["data"]
    assert data["requests"] == 2 and data["total_tokens"] == 234
    assert data["cached_input_tokens"] == 144
    assert not tools.resume_session(session.root, "other", detail="usage")["ok"]


def test_budget_changes_with_real_receipts(session):
    from bioflow.services.hooks import dispatch

    save(session, completed_steps=[str(i) + "x" * 140 for i in range(30)])
    before = memory(session)
    long = {"id": "big", "usage": {"input_tokens": 50000, "output_tokens": 3000}}
    dispatch(session, long, session_key="daily")
    small = memory(session)
    assert len(canonical_json(small)) < len(canonical_json(before))
    assert memory(session, max_chars=2000) == before
    assert token_usage.adaptive_budget(session, "daily", 3000) < 3000
    assert token_usage.adaptive_budget(session, "unknown", 3000) == 3000
    assert context.get_context(session, detail="auto", session_key="daily")
    for i in range(5):
        dispatch(session, {**A, "id": str(i)}, session_key="daily")
    assert memory(session) == before


def test_archive_repeated_and_explicit_session_comparison(session):
    save(session, session_key="previous", completed_steps=["done", "private fact"])
    for i in range(40):
        save(session, completed_steps=[f"step-{i}", "done"])
    save(session, completed_steps=["done"], next_steps=["step-1"])
    result = memory(session)
    assert result["history_limited"] and result["archive"]["checkpoints"] == 33
    assert result["archive"]["repeated_steps"] > 0
    assert "step-1" not in result["archived_completed"]
    assert "step-32" in result["archived_completed"]
    assert "overlap" not in result
    compared = memory(session, compare_session="previous")
    assert compared["overlap"] == 1 and "private fact" not in str(compared)
    save(session, session_key="previous", task="different")
    assert not tools.resume_session(
        session.root, "daily", detail="memory", compare_session="previous"
    )["ok"]


def test_incremental_new_edges(session, qc_chain, monkeypatch):
    from bioflow.storage.repositories import Repository

    warm_cache.warm(session)
    rid = make_run(
        session, make_node(session, "1.数据质控", "merge"), inputs=[qc_chain["deg"], qc_chain["qc"]]
    )
    expected = sorted(session.repo.dependency_edges())
    with monkeypatch.context() as m:
        m.setattr(Repository, "dependency_edges", lambda *a: pytest.fail("full graph read"))
        result = warm_cache.warm(session, incremental=True)
    assert result["patched"]["graph"] == 1
    graph = warm_cache.read(session, "graph")
    assert [tuple(e) for e in graph[1]] == expected
    assert rid in {n["run_id"] for n in graph[0]}
    warm_cache.warm(session)
    assert warm_cache.read(session, "graph") == graph


def test_event_stream_handles_non_usage_and_retries(session):
    from io import BytesIO

    from bioflow.services import hooks

    def sample(n):
        return {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {"total_token_usage": {"input_tokens": n, "output_tokens": 10}},
            },
        }

    rows = [
        {"type": "turn_context", "content": "sensitive"},
        sample(1),
        sample(40001),
        sample(40001),
    ]
    stream = BytesIO("\n".join(map(json.dumps, rows)).encode())
    result = hooks.consume_stream(session, stream, session_key="one")
    assert result == {"recorded": 2, "ignored": 1, "duplicates": 1}
    assert token_usage.report(session, session_key="one")["total_tokens"] == 40011
    with pytest.raises(UsageError):
        hooks.dispatch(session, sample(10), session_key="one")
    with pytest.raises(UsageError):
        hooks.dispatch(session, A, session_key="one")
    assert token_usage.adaptive_budget(session, "one", 3000) == 1500


def test_workflow_event_is_an_observation_only(session, qc_chain):
    from bioflow.services import hooks

    rid = qc_chain["qc"]
    before = session.repo.run(rid)
    payload = {
        "type": "bioflow.job.v1",
        "run_id": rid,
        "observation": {
            "job_id": "task-10",
            "scheduler": "nextflow",
            "status": "FAILED",
            "observed_at": "2026-12-01T00:00:00Z",
        },
    }
    assert hooks.dispatch(session, payload)["observation_result"] == "recorded"
    assert hooks.dispatch(session, payload)["observation_result"] == "unchanged"
    assert session.repo.run(rid) == before
    del payload["observation"]["observed_at"]
    with pytest.raises(UsageError):
        hooks.dispatch(session, payload)


def test_version_source():
    import tomllib
    from pathlib import Path

    from bioflow import __version__

    config = tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text())
    assert __version__ == "4.2.0"
    assert "/src/bioflow/services/versions.py" in config["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    assert config["tool"]["hatch"]["version"]["path"] == "src/bioflow/__init__.py"


def test_budget_preserves_checkpoint_and_delta_scope(session, qc_chain):
    from bioflow.services import hooks

    save(session, run_ids=[qc_chain["cluster"]], open_errors=["check"], next_steps=["inspect"])
    scope = {"detail": "auto", "session_key": "daily"}
    snapshot = context.get_context(session, **scope, since="start")
    hooks.dispatch(
        session,
        {"id": "big1", "usage": {"input_tokens": 20000, "output_tokens": 500}},
        session_key="daily",
    )
    result = context.get_context(session, **scope)
    assert len(canonical_json(result)) <= 1500
    assert result["current_runs"][0]["run_id"] == qc_chain["cluster"]
    assert context.get_context(session, **scope, since=snapshot["token"])["kind"] == "unchanged"
    small = memory(session)
    assert small["next_steps"] and small["open_errors"] and small["runs"]


def test_hook_and_checkpoint_conflict_cannot_poison_usage(session):
    from bioflow.services import hooks

    save(session, evidence={"token_usage": A})
    with pytest.raises(UsageError):
        hooks.dispatch(session, {**B, "id": "one"}, session_key="daily")
    assert token_usage.report(session, session_key="daily")["total_tokens"] == 112


def test_release_assets(tmp_path):
    import zipfile

    from scripts.release_check import verify_wheel

    wheel = tmp_path / "bad.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("bioflow/__init__.py", "")
    with pytest.raises(ValueError):
        verify_wheel(wheel)


def test_flat_checkpoint_and_hook_replay(session):
    from bioflow.services import hooks

    flat = {"id": "flat", "input_tokens": 30, "output_tokens": 12}
    save(session, evidence={"token_usage": flat})
    hooks.dispatch(session, flat, session_key="daily")
    assert token_usage.report(session, session_key="daily")["total_tokens"] == 42
    with pytest.raises(UsageError):
        save(session, evidence={"token_usage": {**flat, "input_tokens": 20}})
