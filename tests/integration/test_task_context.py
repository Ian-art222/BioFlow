import json

import pytest

from bioflow.core.errors import UsageError
from bioflow.core.ids import canonical_json
from bioflow.core.models import CheckpointSpec
from bioflow.mcp import tools
from bioflow.services import checkpoints, context
from bioflow.storage.repositories import Repository
from tests.conftest import make_node, make_run


def save(session, **args):
    return checkpoints.save_checkpoint(
        session, CheckpointSpec(**{"task": "review", "session_key": "active", **args})
    )


def ask(session, **args):
    return context.get_context(session, **{"session_key": "active", "detail": "task", **args})


def test_budget_prefers_pinned_run_and_neighbor_files(session, qc_chain, cli_env):
    q = qc_chain
    for _ in range(5):
        make_run(session, q["node_qc"], params={"other": "ignore" * 200})
    save(session, run_ids=[q["cluster"]])
    data = ask(session)
    assert len(canonical_json(data)) <= 3000
    rows = data["current_runs"]
    assert rows[0]["run_id"] == q["cluster"] and rows[0]["relevance"] == "checkpoint"
    assert q["harmony"] in {r["run_id"] for r in rows}
    assert {r["run_id"] for r in rows} <= {
        q[k] for k in ("cluster", "harmony", "annotation", "deg")
    }
    assert not any("params" in r for r in rows)
    assert data["current_artifacts"]
    assert data["next_cursor"]
    cli = json.loads(
        cli_env("--json", "context", "--detail", "task", "--session-key", "active").stdout
    )
    assert {**cli["data"], "warnings": cli["warnings"]} == data
    assert tools.get_context(session.root, detail="task", session_key="active")["data"] == data
    with pytest.raises(UsageError):
        context.get_context(
            session, detail="summary", session_key="active", cursor=data["next_cursor"]
        )


def test_artifact_focus_and_unavailable_warning(session, qc_chain):
    node = make_node(session, "1.数据质控", "Earlier")
    rid = make_run(session, node, outputs=[f"1.数据质控/o{i}.txt" for i in range(20)])
    last = session.repo.refs_of_run(rid)[-1]
    (session.root / last["relpath"]).unlink()
    make_run(session, node)
    save(session, artifact_ids=[last["id"]])
    data = ask(session, max_chars=1450)
    assert len(canonical_json(data)) <= 1450
    assert data["current_runs"][0]["run_id"] == rid
    assert data["unavailable_artifacts"][0]["artifact_id"] == last["id"]
    assert any(w["code"] == "missing_artifacts" for w in data["warnings"])
    assert data["truncated"] and len(data["current_artifacts"]) < 20


def test_task_text_and_explicit_search_do_not_mix_sessions(session, qc_chain):
    q = qc_chain
    save(session, task="核对 Harmony 的数据")
    save(session, session_key="B", task="private note", run_ids=[q["deg"]])
    data = ask(session)
    assert [r["run_id"] for r in data["current_runs"]] == [q["harmony"]]
    assert data["current_runs"][0]["relevance"] == "task"
    assert "private note" not in str(data)
    assert ask(session, query="absent-12345")["current_runs"] == []
    assert [r["run_id"] for r in ask(session, query="deg_v1.csv")["current_runs"]] == [q["deg"]]
    assert ask(session, session_key="missing")["current_runs"] and "checkpoint" not in ask(
        session, session_key="missing"
    )


def test_task_history_scope_and_delta(session, qc_chain):
    q = qc_chain
    save(session, run_ids=[q["cluster"]])
    base = ask(session, since="start")
    assert ask(session, since=base["token"])["kind"] == "unchanged"
    with session.write() as tx:
        Repository(tx.conn).update_run(q["cluster"], validity="invalidated")
        session.event(tx, "synthetic")
    now = ask(session)
    assert q["cluster"] not in {r["run_id"] for r in now["current_runs"]}
    assert any(w["code"] == "checkpoint_references_invalid_run" for w in now["warnings"])
    assert ask(session, include_history=True)["historic_runs"][0]["run_id"] == q["cluster"]
    assert ask(session, since=base["token"])["kind"] != "unchanged"


def test_pagination_does_not_skip_task_records(session, qc_chain):
    q = qc_chain
    save(session, run_ids=[q["cluster"]])
    cursor = None
    seen = []
    for _ in range(6):
        part = ask(session, max_chars=1150, top_k=4, cursor=cursor)
        assert len(canonical_json(part)) <= 1150
        seen.extend(r["run_id"] for r in part["current_runs"])
        cursor = part.get("next_cursor")
        if not cursor:
            break
    assert (
        not cursor
        and len(seen) == 4
        and set(seen) == {q["cluster"], q["harmony"], q["annotation"], q["deg"]}
    )


def test_budget_favors_explicit_filename_and_reports_omissions(session, qc_chain):
    rid = make_run(
        session, qc_chain["node_qc"], outputs=[f"1.数据质控/report{i}.csv" for i in range(12)]
    )
    save(session, run_ids=[rid])
    data = ask(session, query="report11.csv", max_chars=1350)
    assert data["current_artifacts"][0]["relpath"].endswith("report11.csv")
    assert data["files_omitted"] == 12 - len(data["current_artifacts"])
    assert data["truncated"]
    full = ask(session, query="report11.csv", max_chars=10000)
    assert len(full["current_artifacts"]) == 12 and not full["truncated"]


def test_task_explicit_scope_and_history_identity(session, qc_chain):
    q = qc_chain
    module = session.repo.module_by_relpath("2.细胞聚类")["id"]
    save(session, module_id=module, run_ids=[q["harmony"]])
    data = ask(session, module_id=module)
    assert q["qc"] not in str(data["current_runs"])
    with session.write() as tx:
        Repository(tx.conn).update_run(q["harmony"], validity="invalidated")
        session.event(tx, "synthetic")
    historic = ask(session, module_id=module, include_history=True)["historic_runs"][0]
    assert historic["version"] == 1 and historic["relevance"] == "checkpoint"
    assert "validation_status" in historic


def test_task_next_step_names_file_in_selected_run(session, qc_chain):
    rid = make_run(
        session, qc_chain["node_qc"], outputs=[f"1.数据质控/report{i}.csv" for i in range(10)]
    )
    save(session, run_ids=[rid], next_steps=["检查 report9.csv。"])
    result = ask(session, max_chars=1350)
    assert result["current_artifacts"][0]["relpath"].endswith("report9.csv")
    assert len(canonical_json(result)) <= 1350
