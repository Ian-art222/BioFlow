import pytest

from bioflow.core.errors import ConflictError, UsageError
from bioflow.core.ids import canonical_json
from bioflow.mcp import tools
from bioflow.services.context import get_context
from bioflow.storage.repositories import Repository
from tests.conftest import make_node, make_run


def test_summary_pages_stay_in_scope(session, qc_chain):
    revision = session.revision
    full = get_context(session)
    expected = [r["run_id"] for r in full["current_runs"]]
    ids = []
    cursor = None
    for size in [2, 2, 1]:
        result = tools.get_context(session.root, detail="summary", top_k=2, cursor=cursor)
        assert result["ok"], result
        page = result["data"]
        assert len(page["current_runs"]) == size
        for r in page["current_runs"]:
            assert "params" not in r
            assert {
                "validation_status",
                "validity",
                "execution_status",
                "review_status",
            } <= r.keys()
            ids.append(r["run_id"])
        cursor = page.get("next_cursor")
        if size == 2:
            assert cursor
            with pytest.raises(UsageError):
                get_context(session, query="other", top_k=2, cursor=cursor, summary=True)
    assert ids == expected and cursor is None
    assert session.revision == revision
    cursor = get_context(session, top_k=1)["next_cursor"]
    make_node(session, "1.数据质控", "revision")
    with pytest.raises(ConflictError):
        get_context(session, top_k=1, cursor=cursor)


def test_budget_includes_warnings_and_cursor(session, qc_chain):
    run = make_run(session, qc_chain["node_qc"], params={"key": "甲" * 20000})
    for compact in (True, False):
        cursor = None
        seen = []
        for _ in range(8):
            data = get_context(session, compact=compact, max_chars=1350, cursor=cursor)
            assert len(canonical_json(data)) <= 1350
            assert data["current_runs"]
            seen.extend(r["run_id"] for r in data["current_runs"])
            cursor = data.get("next_cursor")
            if not cursor:
                break
        assert not cursor and len(seen) == len(set(seen)) == 6
        assert run in seen
    with pytest.raises(UsageError):
        get_context(session, max_chars=4)
    with pytest.raises(UsageError):
        get_context(session, top_k=-1)


def test_context_reads_references_only_for_returned_runs(session, qc_chain, monkeypatch):
    original = Repository.refs_of_run
    fetched = []

    def tracked(repo, run_id):
        fetched.append(run_id)
        return original(repo, run_id)

    monkeypatch.setattr(Repository, "refs_of_run", tracked)
    for query in [None, "deg_v1.csv"]:
        fetched.clear()
        data = get_context(session, query=query, compact=True, top_k=1)
        assert len(data["current_runs"]) == 1
        assert fetched == [data["current_runs"][0]["run_id"]]


def test_history_pages_do_not_mix_results(session, qc_chain):
    failed = [make_run(session, qc_chain["node_qc"], status="failed") for _ in range(3)]
    old, current = [], []
    cursor = None
    for _ in range(4):
        page = get_context(session, top_k=2, include_history=True, cursor=cursor, compact=True)
        current.extend(x["run_id"] for x in page["current_runs"])
        old.extend(x["run_id"] for x in page["historic_runs"])
        cursor = page.get("next_cursor")
        if not cursor:
            break
    assert len(current) == len(set(current)) == 5
    assert set(old) == set(failed) and len(old) == 3
    assert not set(old).intersection(current) and cursor is None
