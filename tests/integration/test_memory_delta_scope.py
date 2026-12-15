import json
import os
import subprocess
import sys

import pytest

from bioflow.core.errors import UsageError
from bioflow.core.models import CheckpointSpec
from bioflow.services import checkpoints, context, context_delta
from tests.conftest import make_node, make_run


def save(session, tid=None, **kwargs):
    return checkpoints.save_checkpoint(
        session,
        CheckpointSpec(task="same", task_action="save" if tid else "create", task_id=tid, **kwargs),
    )["task"]["task_id"]


def read(session, tid, since="start", **options):
    return checkpoints.resume_session(
        session, session_key="default", task_id=tid, since=since, detail="memory", **options
    )


def test_same_text_different_task_and_projection(session):
    a = save(session)
    page = read(session, a)
    ctx = context.get_context(session, session_key="default", since="start")
    b = save(session)
    with pytest.raises(UsageError):
        read(session, b, page["token"])
    with pytest.raises(UsageError):
        context.get_context(session, session_key="default", since=ctx["token"])
    with pytest.raises(UsageError):
        read(session, a, page["token"], compact_runs=True)
    rev = session.revision
    for name, token in (("memory_token", page["token"]), ("context_token", ctx["token"])):
        with pytest.raises(UsageError):
            checkpoints.save_checkpoint(
                session, CheckpointSpec(task="same", task_id=b), **{name: token}
            )
    assert session.revision == rev
    save(session, a, step_id="new")
    with pytest.raises(UsageError):
        read(session, a, page["token"])


def test_reorder_rollback_and_lost_snapshot(session, monkeypatch):
    node = make_node(session, "1.数据质控", "choices")
    ids = [make_run(session, node) for _ in range(4)]
    tid = save(session, run_ids=ids)
    first = read(session, tid)
    checkpoints.save_checkpoint(
        session,
        CheckpointSpec(task="same", task_id=tid, run_ids=ids[::-1]),
        memory_token=first["token"],
    )
    monkeypatch.setattr(context_delta, "baselines", context_delta.Baselines())
    fresh = read(session, tid, "lost")
    assert fresh["kind"] == "snapshot"
    assert read(session, tid, "checkpoint") == fresh
    delta = read(session, tid, first["token"])
    assert delta["kind"] == "delta" and delta["base_token"] == first["token"]
    assert context_delta.merge_memory(first, delta) == fresh
    for invalid in (None, fresh, {**first, "context": {}}):
        with pytest.raises(UsageError, match="start"):
            context_delta.merge_memory(invalid, delta)
    save(session, tid, run_ids=ids)
    back = read(session, tid, fresh["token"])
    assert context_delta.merge_memory(fresh, back) == read(session, tid)
    assert read(session, tid, "lost") == read(session, tid)


def test_compressed_view_and_portable_cli(session, tmp_path):
    tid = save(session, completed_steps=[str(n) for n in range(30)])
    first = read(session, tid, compact_runs=True)
    args = [
        sys.executable,
        "-c",
        "from bioflow.cli.main import main; main()",
        "--project",
        str(session.root),
        "--json",
        "checkpoint",
        "memory",
        "--session-key",
        "default",
        "--task-id",
        tid,
    ]

    def cli(*opts):
        out = subprocess.check_output([*args, *opts], env=dict(os.environ))
        return json.loads(out)["data"]

    baseline = cli("--since", "start")
    source = tmp_path / "baseline.json"
    source.write_text(json.dumps({"ok": True, "data": baseline}))
    save(session, tid, next_steps=["resume"])
    reply = read(session, tid, first["token"], compact_runs=True)
    assert context_delta.merge_memory(first, reply) == read(session, tid, compact_runs=True)
    delta = cli("--since-file", str(source))
    assert delta["kind"] == "delta"
    assert context_delta.merge_memory(baseline, delta) == cli("--since", "start")
