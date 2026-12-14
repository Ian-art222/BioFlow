import json

import pytest

from bioflow.core.errors import UsageError
from bioflow.core.ids import canonical_json
from bioflow.core.models import CheckpointSpec
from bioflow.mcp import tools
from bioflow.services import branches, checkpoints, context
from bioflow.storage.repositories import Repository
from tests.conftest import make_run


def test_index_saves_context_and_never_claims_file_availability(
    session, qc_chain, cli_env, monkeypatch
):
    rid = make_run(
        session,
        qc_chain["node_qc"],
        params={"secret": "x" * 3000},
        outputs=[f"1.数据质控/out{i}.txt" for i in range(15)],
    )
    checkpoints.save_checkpoint(session, CheckpointSpec(task="private task", run_ids=[rid]))
    normal = tools.get_context(session.root, query="out14.txt", detail="compact")

    def forbidden(*args):
        pytest.fail("index view must not open candidate artifacts")

    monkeypatch.setattr(context, "artifact_availability", forbidden)
    brief = tools.get_context(session.root, query="out14.txt", detail="index")
    assert brief["ok"] and len(canonical_json(brief)) < len(canonical_json(normal)) // 3
    data = brief["data"]
    assert data["artifacts_checked"] is False
    assert "current_artifacts" not in data and "private task" not in str(data)
    row = data["current_runs"][0]
    assert row["run_id"] == rid and "params" not in row and "method" not in row
    assert {
        "execution_status",
        "validation_status",
        "review_status",
        "validity",
        "input_complete",
    } <= row.keys()
    result = cli_env("--json", "context", "--detail", "index", "-q", "out14.txt")
    cli = json.loads(result.stdout)
    assert result.exit_code == 0 and {**cli["data"], "warnings": cli["warnings"]} == data
    assert not tools.get_context(session.root, detail="typo")["ok"]


def test_context_scopes_branch_before_filtering_and_never_loads_global_graph(
    session, qc_chain, monkeypatch
):
    q = qc_chain
    b = branches.create_branch(session, name="trial", tips=[q["deg"], q["annotation"]])["branch"]
    mid = session.repo.module_by_relpath("1.数据质控")["id"]

    def forbidden(*args):
        pytest.fail("context fetched whole graph or decoded full run")

    for attr in ("nodes", "dependency_edges", "run", "find_run"):
        monkeypatch.setattr(Repository, attr, forbidden)
    view = context.get_context(session, branch_id=b["id"], module_id=mid)
    assert [r["run_id"] for r in view["current_runs"]] == [q["qc"]]
    assert view["project_summary"]["modules"][0]["runs"] == 1
    assert len(context.get_context(session, branch_id=b["id"])["current_runs"]) == 5
    assert context.get_context(session, branch_id=b["id"], query="qc_v1.rds")["current_runs"]


def test_context_batch_queries_and_checkpoint_warnings(session, qc_chain):
    ids = [make_run(session, qc_chain["node_qc"], params={"i": i}) for i in range(30)]
    with session.write() as tx:
        Repository(tx.conn).update_run(ids[0], evidence={"exit_code": 1})
        session.event(tx, "synthetic")
    checkpoints.save_checkpoint(session, CheckpointSpec(task="check", run_ids=ids))
    log = []
    session.db.connection.set_trace_callback(log.append)
    try:
        result = context.get_context(session, top_k=30, compact=True, max_chars=50000)
    finally:
        session.db.connection.set_trace_callback(None)
    assert len(log) < 20
    assert len(result["current_runs"]) == 30
    assert ids[0] not in {r["run_id"] for r in result["current_runs"]}
    assert any(w["code"] == "checkpoint_references_invalid_run" for w in result["warnings"])
    assert all("env_json" not in statement for statement in log)


def test_index_pagination_and_rank_across_ties(session, qc_chain):
    q = qc_chain
    ids = [make_run(session, q["node_qc"], params={"key": ["西南", "foo"]}) for _ in range(9)]
    with session.write() as tx:
        tx.conn.execute("UPDATE runs SET created_at='2025-01-01' WHERE node_id=?", (q["node_qc"],))
        session.event(tx, "synthetic")
    cursor = None
    seen = []
    for _ in range(3):
        data = context.get_context(
            session, detail="index", query="西南 foo", top_k=3, cursor=cursor
        )
        seen.extend(r["run_id"] for r in data["current_runs"])
        cursor = data.get("next_cursor")
        if cursor:
            with pytest.raises(UsageError):
                context.get_context(session, summary=True, query="西南 foo", top_k=3, cursor=cursor)
    assert seen == ids and cursor is None


def test_open_project_defers_large_text_but_keeps_rules(session, qc_chain):
    (session.root / "AGENTS.md").write_text("project rules")
    (session.root / "Project_Progress.txt").write_text("private progress" * 300)
    (session.root / "Project_Parameters.txt").write_text("private parameters" * 300)
    full = tools.open_project(session.root)["data"]
    lean = tools.open_project(session.root, detail="index")["data"]
    assert lean["documents"]["rules"] == full["documents"]["rules"]
    assert lean["documents"]["progress"]["status"] == "deferred"
    assert len(canonical_json(lean)) < len(canonical_json(full)) // 2
    assert "private" not in str(lean) and lean["context"]["artifacts_checked"] is False
    page = tools.open_project(session.root, detail="index", document="progress")["data"]
    assert page["documents"]["progress"] == full["documents"]["progress"]


def test_budget_search_is_bounded_and_keeps_artifacts_on_their_page(session, qc_chain, monkeypatch):
    for i in range(50):
        make_run(session, qc_chain["node_qc"], outputs=[f"1.数据质控/o{i}.txt"])
    counts = []

    def measure(obj):
        if isinstance(obj, dict) and "current_runs" in obj:
            counts.append(len(obj["current_runs"]))
        return canonical_json(obj)

    monkeypatch.setattr(context, "canonical_json", measure)
    first = context.get_context(session, compact=True, top_k=10000, max_chars=2600)
    assert len(counts) < 16 and len(canonical_json(first)) <= 2600
    assert first["truncated"] and first["next_cursor"]
    second = context.get_context(
        session, compact=True, top_k=10000, max_chars=2600, cursor=first["next_cursor"]
    )
    expected = context.get_context(session, compact=True, top_k=10, max_chars=50000)
    ids = []
    for page in [first, second]:
        here = [r["run_id"] for r in page["current_runs"]]
        assert here and all(a["producing_run_id"] in here for a in page["current_artifacts"])
        ids.extend(here)
    assert ids == [r["run_id"] for r in expected["current_runs"]][: len(ids)]
