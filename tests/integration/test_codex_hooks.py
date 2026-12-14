"""Synthetic Codex command hook events, without reading a transcript."""

import json
import shlex
from io import BytesIO

import pytest

from bioflow.core.errors import UsageError
from bioflow.core.models import CheckpointSpec
from bioflow.services import checkpoints, hooks, token_usage


def event(root, **changes):
    return {
        "cwd": str(root),
        "hook_event_name": "PostModelRequest",
        "request_id": "sensitive-request",
        "session_id": "private-session",
        "turn_id": "private-turn",
        "kind": "sampling",
        "status": "completed",
        "model": "example",
        "transcript_path": "/not/read",
        "last_assistant_message": "secret",
        "token_usage": {
            "input_tokens": 130,
            "cached_input_tokens": 20,
            "output_tokens": 17,
            "reasoning_output_tokens": 5,
            "total_tokens": 147,
        },
        **changes,
    }


def invoke(root, **changes):
    payload = BytesIO(json.dumps(event(root, **changes)).encode())
    return hooks.codex(root, payload, session_key="daily")


def test_host_hook_counts_only_completed_requests(session):
    rev = session.revision
    for options in (
        {},
        {},
        {"kind": "foreground_compaction", "request_id": "other"},
        {"status": "failed"},
        {"token_usage": None},
    ):
        assert invoke(session.root, **options) == {}
    usage = token_usage.report(session, session_key="daily")
    assert (usage["requests"], usage["total_tokens"], usage["uncached_input_tokens"]) == (
        2,
        294,
        220,
    )
    assert session.revision == rev
    logs = str(session.repo.events(limit=2))
    assert all(
        v not in logs
        for v in ["sensitive-request", "private-session", "private-turn", "secret", "/not/read"]
    )
    with pytest.raises(UsageError):
        invoke(session.root, token_usage={"input_tokens": 1, "output_tokens": 1})
    with pytest.raises(UsageError):
        invoke(session.root, request_id=None)
    assert token_usage.report(session, session_key="daily") == usage


def test_host_hook_scope_and_read_only_recovery(session, monkeypatch):
    root = session.root
    start = dict(hook_event_name="SessionStart", source="startup")
    assert invoke(root, **start) == {}
    saved = checkpoints.save_checkpoint(
        session,
        CheckpointSpec(
            session_key="daily",
            task="task",
            next_steps=["verify"],
            open_errors=["review"],
            evidence={"private": "sensitive-info"},
        ),
    )
    assert invoke(root, cwd=str(root.parent)) == {}
    assert invoke(root, cwd=str(root / "nested"), **start) == {}
    assert invoke(root, hook_event_name="Stop", type="bioflow.job.v1") == {}
    assert invoke(root, hook_event_name="SessionStart", source="other") == {}
    from bioflow.runtime import Session

    original = Session.open

    def readonly(**kwargs):
        assert kwargs["read_only"]
        return original(**kwargs)

    monkeypatch.setattr(Session, "open", readonly)
    for source in ["startup", "compact", "resume"]:
        result = invoke(root, hook_event_name="SessionStart", source=source)["hookSpecificOutput"]
        assert result["hookEventName"] == "SessionStart"
        context = result["additionalContext"]
        assert all(s in context for s in (saved["id"], "verify", "review", "unconfirmed"))
        assert "sensitive-info" not in context and "secret" not in context
    with pytest.raises(UsageError):
        token_usage.report(session, session_key="daily")


def test_hook_config_bound_to_absolute_argv(session, tmp_path):
    executable = tmp_path / "space ' $(test)"
    executable.touch(mode=0o700)
    key = "run ' $(test)"
    config = hooks.codex_config(session.root, executable, session_key=key)
    assert set(config["hooks"]) == {"PostModelRequest", "SessionStart"}
    for groups in config["hooks"].values():
        command = groups[0]["hooks"][0]
        assert command["type"] == "command"
        assert shlex.split(command["command"]) == [
            str(executable),
            "--project",
            str(session.root),
            "codex-hook",
            "--session-key",
            key,
        ]


@pytest.mark.parametrize("payload", [b"[]", b"{", b" " * (4 * 1024 * 1024 + 1)])
def test_hook_rejects_invalid_envelope(session, payload):
    with pytest.raises(UsageError):
        hooks.codex(session.root, BytesIO(payload), session_key="daily")


def test_host_memory_preserves_run_scope_under_token_pressure(session):
    from bioflow.core.ids import canonical_json
    from bioflow.storage.repositories import Repository
    from tests.conftest import make_node, make_run

    ids = [make_run(session, make_node(session, "1.数据质控", f"n{i}")) for i in range(4)]
    for i in range(12):
        spec = CheckpointSpec(
            session_key="daily",
            task="复核历史任务交接记录",
            run_ids=ids,
            open_errors=["a" * 123],
            next_steps=["b" * 134],
            completed_steps=["review", f"done-{i}"],
        )
        checkpoints.save_checkpoint(session, spec)
    invoke(session.root, token_usage={"input_tokens": 21000, "output_tokens": 12})

    def restored():
        hook = invoke(session.root, hook_event_name="SessionStart", source="compact")
        message = hook["hookSpecificOutput"]["additionalContext"]
        return json.loads(message.split("\n", 1)[1])

    memory = restored()
    assert len(canonical_json(memory)) <= 1000
    assert memory["next_steps"] == spec.next_steps and memory["open_errors"] == spec.open_errors
    assert memory["run_ids"] == ids and memory["shared_run_state"]["usable"]
    assert "runs" not in memory and not memory.get("omitted", {}).get("runs")
    regular = checkpoints.resume_session(
        session, session_key="daily", detail="memory", max_chars=2000
    )
    assert "shared_run_state" not in regular and [r["run_id"] for r in regular["runs"]] == ids
    with session.write() as tx:
        Repository(tx.conn).update_run(ids[-1], validity="invalidated")
        session.event(tx, "test")
    mixed = restored()
    assert "shared_run_state" not in mixed
    assert mixed["runs"][0]["run_id"] == ids[-1] and not mixed["runs"][0]["usable"]


def test_hook_reports_reference_cap_and_does_not_apply_shared_state_to_omissions(session):
    from tests.conftest import make_node, make_run

    ids = [make_run(session, make_node(session, "1.数据质控", f"n{i}")) for i in range(13)]
    checkpoints.save_checkpoint(
        session, CheckpointSpec(session_key="daily", task="group", run_ids=ids)
    )
    reply = invoke(session.root, hook_event_name="SessionStart", source="resume")
    memory = json.loads(reply["hookSpecificOutput"]["additionalContext"].split("\n", 1)[1])
    assert memory["run_ids"] == ids[:12] and memory["omitted"]["run_ids"] == 1
    assert memory["truncated"]


def test_long_hook_budget_never_silently_drops_references(session):
    from bioflow.core.ids import canonical_json
    from tests.conftest import make_node, make_run

    ids = [make_run(session, make_node(session, "1.数据质控", f"dense-{i}")) for i in range(5)]
    for i in range(15):
        spec = CheckpointSpec(
            session_key="dense",
            task="带引号的任务",
            open_errors=['标记 "阻塞" ' * 11],
            next_steps=["下一步：核对\n" * 14],
            run_ids=ids,
            completed_steps=["重复项", f"工作记录 {i}"],
        )
        checkpoints.save_checkpoint(session, spec)
    for budget in range(700, 1600, 17):
        memory = checkpoints.resume_session(
            session, session_key="dense", detail="memory", compact_runs=True, max_chars=budget
        )
        assert len(canonical_json(memory)) <= budget
        visible = memory.get("run_ids", [])
        assert visible == ids[: len(visible)]
        assert bool(visible) == ("shared_run_state" in memory)
        assert len(visible) + memory.get("omitted", {}).get("run_ids", 0) == len(ids)
        assert memory["archive"]["checkpoints"] == 7


def test_hook_keeps_active_tail_and_bounds_history_without_changing_full_memory(session):
    for i in range(18):
        checkpoints.save_checkpoint(
            session,
            CheckpointSpec(session_key="daily", task="task", completed_steps=[f"old {i}"]),
        )
    step = '核对 "引用"\n' * 21 + "只查最后一条的直接上游"
    checkpoints.save_checkpoint(
        session,
        CheckpointSpec(session_key="daily", task="task", next_steps=[step]),
    )
    hook = invoke(session.root, hook_event_name="SessionStart", source="resume")
    data = json.loads(hook["hookSpecificOutput"]["additionalContext"].split("\n", 1)[1])
    assert data["next_steps"] == [step]
    assert data["prior_completed"] == ["old 17", "old 16"]
    assert data["truncated"] and data["omitted"] == {"prior_completed": 5, "archived_completed": 11}
    full = checkpoints.resume_session(session, session_key="daily", detail="memory")
    assert len(full["prior_completed"]) == 7 and len(full["archived_completed"]) == 11


def test_hook_never_promotes_second_step_when_first_does_not_fit(session):
    checkpoints.save_checkpoint(
        session,
        CheckpointSpec(session_key="daily", task="task", next_steps=["x" * 300, "do later"]),
    )
    data = checkpoints.resume_session(
        session, session_key="daily", detail="memory", max_chars=230, compact_runs=True
    )
    assert not data.get("next_steps")
    assert data["truncated"] and data["omitted"]["next_steps"] == 2


@pytest.mark.parametrize("field", ["next_steps", "open_errors"])
def test_hook_warns_to_recover_incomplete_active_text_only(session, field):
    for length, warns in ((180, False), (3000, True)):
        checkpoints.save_checkpoint(
            session,
            CheckpointSpec(session_key="daily", task="task", **{field: ["x" * length]}),
        )
        hook = invoke(session.root, hook_event_name="SessionStart", source="resume")
        prefix, body = hook["hookSpecificOutput"]["additionalContext"].split("\n", 1)
        assert ("补读完整检查点" in prefix) == warns
        assert json.loads(body)["truncated"] == warns


def test_native_hook_keeps_last_result_with_long_current_step_under_pressure(session):
    from bioflow.core.ids import canonical_json
    from tests.conftest import make_node, make_run

    ids = [make_run(session, make_node(session, "1.数据质控", f"chain{i}")) for i in range(4)]
    for i in range(15):
        checkpoints.save_checkpoint(
            session,
            CheckpointSpec(session_key="daily", task="audit", completed_steps=[f"past {i}"]),
        )
    step = "核查实际范围，保留原始编号和来源。\n" * 26 + "若上轮计数为零则暂停"
    spec = CheckpointSpec(
        session_key="daily",
        task="audit",
        next_steps=[step],
        completed_steps=["上轮计数为零"],
        open_errors=["仅允许只读核查"],
        run_ids=ids,
    )
    checkpoints.save_checkpoint(session, spec)
    invoke(session.root, token_usage={"input_tokens": 20000, "output_tokens": 10})
    hook = invoke(session.root, hook_event_name="SessionStart", source="resume")
    prefix, raw = hook["hookSpecificOutput"]["additionalContext"].split("\n", 1)
    data = json.loads(raw)
    assert data["next_steps"] == spec.next_steps
    assert data["completed_steps"] == spec.completed_steps
    assert data["run_ids"] == ids and data["open_errors"] == spec.open_errors
    assert "补读" not in prefix and 1000 < len(raw) <= 1500
    assert data["omitted"]["prior_completed"] == 7 and data["truncated"]
    explicit = checkpoints.resume_session(
        session, session_key="daily", detail="memory", compact_runs=True, max_chars=1000
    )
    assert len(canonical_json(explicit)) <= 1000 and explicit["truncated"]


def test_hook_never_replaces_long_latest_result_with_shorter_stale_fact(session):
    from bioflow.core.ids import canonical_json

    newest = "本轮结果 " + "检查" * 115 + "需等待"
    checkpoints.save_checkpoint(
        session,
        CheckpointSpec(
            task="audit",
            session_key="daily",
            next_steps=["根据本轮结果判断"],
            completed_steps=[newest, "旧结果"],
        ),
    )
    hook = invoke(session.root, hook_event_name="SessionStart", source="compact")
    raw = hook["hookSpecificOutput"]["additionalContext"].split("\n", 1)[1]
    assert json.loads(raw)["completed_steps"][0] == newest
    compact = checkpoints.resume_session(
        session, session_key="daily", detail="memory", max_chars=238, compact_runs=True
    )
    assert "旧结果" not in compact.get("completed_steps", [])
    assert len(canonical_json(compact)) <= 238


def test_hook_carries_only_recent_history_needed_to_fill_two_completion_slots(session):
    for i in range(12):
        checkpoints.save_checkpoint(
            session,
            CheckpointSpec(
                session_key="daily", task="audit", completed_steps=[f"r{i}", f"more{i}"]
            ),
        )
    hook = invoke(session.root, hook_event_name="SessionStart", source="resume")
    data = json.loads(hook["hookSpecificOutput"]["additionalContext"].split("\n", 1)[1])
    assert data["completed_steps"] == ["r11", "more11"]
    assert not data.get("prior_completed") and data["omitted"]["prior_completed"] == 14
    assert data["archive"] == {"checkpoints": 4}
    memory = checkpoints.resume_session(session, session_key="daily", detail="memory")
    assert memory["prior_completed"] and "repeated_steps" in memory["archive"]


def test_hook_does_not_widen_automatic_budget_for_unrecoverable_active_text(session):
    spec = CheckpointSpec(
        session_key="daily",
        task="audit",
        completed_steps=["上轮已核对"],
        next_steps=["x" * 3000],
    )
    checkpoints.save_checkpoint(session, spec)
    invoke(session.root, token_usage={"input_tokens": 22000, "output_tokens": 10})
    hook = invoke(session.root, hook_event_name="SessionStart", source="startup")
    prefix, raw = hook["hookSpecificOutput"]["additionalContext"].split("\n", 1)
    assert len(raw) <= 1000 and "补读" in prefix
    assert json.loads(raw)["completed_steps"] == spec.completed_steps


def test_hook_recovery_preserves_short_result_qualifier_within_soft_limit(session):
    from tests.conftest import make_node, make_run

    ids = [make_run(session, make_node(session, "1.数据质控", f"paired{i}")) for i in range(4)]
    current = ["已核对第 2 项，直接关联为零。", "仅核对上游，下游尚未检查。"]
    step = "查看已有记录，暂不修改。" * 48 + "注意前次结果的适用范围"
    checkpoints.save_checkpoint(
        session,
        CheckpointSpec(
            session_key="daily",
            task="scope",
            run_ids=ids,
            next_steps=[step],
            completed_steps=current,
        ),
    )
    invoke(session.root, token_usage={"input_tokens": 20000, "output_tokens": 10})
    hook = invoke(session.root, hook_event_name="SessionStart", source="resume")
    raw = hook["hookSpecificOutput"]["additionalContext"].split("\n", 1)[1]
    data = json.loads(raw)
    assert 1000 < len(raw) <= 1500
    assert data["completed_steps"] == current and data["next_steps"] == [step]
    assert not data["truncated"]


def test_hook_preserves_complete_blocker_before_spending_space_on_completion(session):
    blocker = "当前任务需复核。" * 29 + "冻结所有检查"
    checkpoints.save_checkpoint(
        session,
        CheckpointSpec(
            session_key="daily",
            task="audit",
            completed_steps=["已核对历史状态" * 20],
            open_errors=[blocker],
        ),
    )
    memory = checkpoints.resume_session(
        session, session_key="daily", detail="memory", compact_runs=True, max_chars=500
    )
    assert memory["open_errors"] == [blocker]
    assert memory["omitted"] == {"completed_steps": 1}


def _handoff(session):
    reply = invoke(session.root, hook_event_name="SessionStart", source="resume")
    return json.loads(reply["hookSpecificOutput"]["additionalContext"].split("\n", 1)[1])


def test_cumulative_hook_surfaces_appended_results_across_task_switch(session):
    history = [f"以往第 {i} 轮的已核对事项" * 5 for i in range(25)]
    for key, items in (("daily", history), ("other", ["其他任务"])):
        checkpoints.save_checkpoint(
            session, CheckpointSpec(session_key=key, task="核对", completed_steps=items)
        )
    new = ["本轮直接下游为零", "之前仅检查上游"]
    steps = history + new
    checkpoints.save_checkpoint(
        session, CheckpointSpec(session_key="daily", task="核对", completed_steps=steps)
    )
    invoke(session.root, token_usage={"input_tokens": 20123, "output_tokens": 5})
    view = _handoff(session)
    assert view["completed_steps"] == new and view["truncated"]
    assert view["omitted"]["completed_steps"] == len(history)
    assert "其他任务" not in str(view)
    assert session.repo.latest_checkpoint("daily")["task"]["completed_steps"] == steps
    normal = checkpoints.resume_session(session, session_key="daily", detail="memory")
    assert normal["completed_steps"][0] == history[0]


@pytest.mark.parametrize("switch", ["task", "runs", "same", "reopened"])
def test_hook_reuse_does_not_hide_changed_scopes_or_reopened_results(session, switch, qc_chain):
    base = dict(session_key="daily", task="核对", run_ids=[qc_chain["qc"]])
    previous = ["a", "b", "c"]
    checkpoints.save_checkpoint(
        session,
        CheckpointSpec(
            **base, completed_steps=previous, next_steps=["b"] if switch == "reopened" else []
        ),
    )
    current = previous if switch == "same" else [*previous, "d"]
    if switch == "task":
        base["task"] = "另一项"
    if switch == "runs":
        base["run_ids"] = [qc_chain["deg"]]
    checkpoints.save_checkpoint(session, CheckpointSpec(**base, completed_steps=current))
    m = _handoff(session)
    assert m["completed_steps"] == (["b", "d"] if switch == "reopened" else current)


def test_hook_recovers_full_scope_of_second_result(session):
    step = "上轮状态为未验证时，请核对适用范围。"
    qualifier = "请保留每次检查所用的记录编号及时间。" * 14 + "只适用于第二项"
    spec = CheckpointSpec(
        session_key="daily",
        task="核对",
        next_steps=[step],
        completed_steps=["状态未验证", qualifier],
    )
    checkpoints.save_checkpoint(session, spec)
    assert _handoff(session)["completed_steps"] == spec.completed_steps


@pytest.mark.parametrize("boundary", ["short", "reopen", "scope"])
def test_hook_cumulative_list_resumes_after_interruption(session, qc_chain, boundary):
    original = [qc_chain["qc"]]
    history = ["earlier", "other", "recheck"]

    def record(key, ids, done, pending=()):
        checkpoints.save_checkpoint(
            session,
            CheckpointSpec(
                session_key=key,
                task="audit",
                run_ids=ids,
                completed_steps=done,
                next_steps=list(pending),
            ),
        )

    record("daily", original, history)
    record(
        "daily",
        [qc_chain["deg"]] if boundary == "scope" else original,
        ["short"],
        ["recheck"] if boundary == "reopen" else [],
    )
    record("elsewhere", original, ["latest", "scope"])
    recent = ["latest", "scope"]
    record("daily", original, history + recent)
    expected = {"short": recent, "scope": history + recent, "reopen": ["recheck", *recent]}
    assert _handoff(session)["completed_steps"] == expected[boundary]


@pytest.mark.parametrize("limit", [260, 640, 1000])
def test_hook_keeps_complete_tail_pair_separate_when_checklist_exceeds_window(session, limit):
    from bioflow.core.ids import canonical_json

    steps = ["initial scope", "first check", *[f"{i} " + "a" * 60 for i in range(21)]]
    steps.extend(["本次计数为零", "仅适用第2项"])
    checkpoints.save_checkpoint(
        session,
        CheckpointSpec(
            session_key="daily", task="audit", completed_steps=steps, open_errors=["只读"]
        ),
    )
    m = checkpoints.resume_session(
        session, session_key="daily", detail="memory", compact_runs=True, max_chars=limit
    )
    assert len(canonical_json(m)) <= limit and m["open_errors"] == ["只读"]
    head = m.get("completed_steps", [])
    tail = m.get("completed_tail", [])
    assert head == steps[: len(head)]
    assert len(head) + len(tail) + m["omitted"]["completed_steps"] == len(steps)
    assert not tail or tail == steps[-2:]
    if limit >= 640:
        assert tail == steps[-2:] and head == steps[:2]
    normal = checkpoints.resume_session(session, session_key="daily", detail="memory")
    assert "completed_tail" not in normal


def test_hook_tail_never_displaces_blocker_or_includes_half_a_pair(session):
    spec = CheckpointSpec(
        session_key="daily",
        task="audit",
        completed_steps=[str(i) for i in range(22)] + ["x" * 5000],
        open_errors=["已冻结"],
        next_steps=["核对当前状态"],
    )
    checkpoints.save_checkpoint(session, spec)
    m = _handoff(session)
    assert "completed_tail" not in m
    assert m["open_errors"] == spec.open_errors and m["next_steps"] == spec.next_steps


def test_partial_reuse_keeps_tail_when_remaining_rows_still_overflow(session):
    entries = [str(i) + "x" * 46 for i in range(19)]
    for done in [["prior", "other"], ["prior", "other", *entries]]:
        checkpoints.save_checkpoint(
            session, CheckpointSpec(session_key="daily", task="audit", completed_steps=done)
        )
    m = checkpoints.resume_session(
        session, session_key="daily", detail="memory", compact_runs=True, max_chars=600
    )
    assert m["completed_tail"] == entries[-2:]
    assert m["omitted"]["completed_steps"] == 17
    expanded = _handoff(session)
    assert expanded["completed_steps"] == entries and "completed_tail" not in expanded


def _expand_hook_runs(rows):
    states = {}
    expanded = []
    for entry in rows:
        row = dict(entry)
        if "state_ref" in row:
            assert set(row) == {"state_ref", "run_id", "version", "usable"}
            row.update(states[row.pop("state_ref")])
        if "state_id" in row:
            key = row.pop("state_id")
            states[key] = {k: v for k, v in row.items() if k not in ("run_id", "version", "usable")}
        expanded.append(row)
    return expanded


def test_hook_switches_versions_without_dropping_the_last_reference(session):
    from tests.conftest import make_node, make_run

    node = make_node(session, "1.数据质控", "history")
    ids = [make_run(session, node) for _ in range(8)]
    ids = ids[::2] + ids[1::2]
    spec = CheckpointSpec(
        session_key="daily",
        task="historical versions",
        run_ids=ids,
        next_steps=["查找 v8"],
        open_errors=["仅核对历史版本"],
        completed_steps=["此前读取了 v3", "目标仍为旧版"],
    )
    checkpoints.save_checkpoint(session, spec)
    invoke(session.root, token_usage={"input_tokens": 23000, "output_tokens": 1})
    view = _handoff(session)
    full = checkpoints.resume_session(session, session_key="daily", detail="memory", max_chars=5000)
    assert _expand_hook_runs(view["runs"]) == full["runs"]
    assert view["completed_steps"] == spec.completed_steps
    assert "state_ref" in view["runs"][-1] and "state_ref" not in full["runs"][-1]


def test_hook_mixed_statuses_round_trip_and_never_point_outside_page(session):
    from bioflow.core.ids import canonical_json
    from bioflow.storage.repositories import Repository
    from tests.conftest import make_node, make_run

    node = make_node(session, "1.数据质控", "mixed")
    ids = [make_run(session, node) for _ in range(9)]
    checkpoints.save_checkpoint(
        session, CheckpointSpec(session_key="daily", task="mixed", run_ids=ids)
    )
    with session.write() as tx:
        for rid in ids[1::3]:
            Repository(tx.conn).update_run(rid, validity="invalidated")
        session.event(tx, "test")
    full = checkpoints.resume_session(session, session_key="daily", detail="memory", max_chars=5000)
    assert len(full["runs"]) == 9
    for budget in range(360, 1810, 29):
        m = checkpoints.resume_session(
            session, session_key="daily", detail="memory", max_chars=budget, compact_runs=True
        )
        assert len(canonical_json(m)) <= budget
        rows = m.get("runs", [])
        assert _expand_hook_runs(rows) == full["runs"][: len(rows)]
        assert len(rows) + m.get("omitted", {}).get("runs", 0) == len(ids)
    assert len(rows) == 9 and sum("state_ref" in row for row in rows) == 7


def test_hook_calls_out_missing_current_result_not_just_omitted_history():
    def message(**fields):
        return hooks._codex_context({"truncated": True, **fields}).split("\n", 1)[0]

    assert "补读" in message(omitted={"completed_steps": 2, "runs": 5})
    assert "补读" in message(omitted={"completed_steps": 1}, completed_steps=["首条"])
    assert "补读" in message(completed_steps=["首条", "适用范围…"])
    assert "补读" not in message(omitted={"prior_completed": 7})
    assert "补读" not in message(omitted={"completed_steps": 7}, completed_steps=["a", "b"])
