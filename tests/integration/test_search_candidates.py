"""Search must preserve the reference scorer and stable page order."""

import pytest

from bioflow.services import branches, context, index
from bioflow.storage.repositories import Repository
from tests.conftest import make_run


def test_rank_and_recall(session, qc_chain, monkeypatch):
    q = qc_chain
    ids = [
        make_run(
            session,
            q["node_qc"],
            params={"threshold": i, "query": ["中文", "αβ", None]},
            outputs=[f"1.数据质控/out_{i}.txt"],
        )
        for i in range(6)
    ]
    b = branches.create_branch(session, name="test", tips=[ids[-1], q["deg"]])["branch"]
    index.rebuild(session)

    def search(query, fast, **scope):
        monkeypatch.setenv("BIOFLOW_SEARCH_FAST", fast)
        result = []
        cursor = None
        for _ in range(12):
            page = context.get_context(session, query=query, top_k=2, cursor=cursor, **scope)
            result.extend((r["run_id"], r["match_score"]) for r in page["current_runs"])
            cursor = page.get("next_cursor")
            if not cursor:
                return result
        pytest.fail("unstable cursor")

    for term in (ids[1], "中文", "threshold 4", "αβ", "None", "out_3.txt", "QC", "QC_v1"):
        assert search(term, "1") == search(term, "0")
    assert len(search("中文", "1")) == 6
    assert [rid for rid, _ in search("中文", "1", branch_id=b["id"])] == [ids[-1]]


@pytest.mark.parametrize("problem", ["missing", "stale", "no_hits"])
def test_fallback_diagnostics(session, qc_chain, problem):
    index.rebuild(session)
    with session.write(bump_revision=False) as tx:
        if problem == "missing":
            tx.conn.execute("DROP TABLE context_fts")
        elif problem == "stale":
            tx.conn.execute("UPDATE context_index_meta SET value='-1' WHERE key='revision'")
        else:
            tx.conn.execute("DELETE FROM context_fts")
        session.event(tx, "synthetic_index_change")
    page = context.get_context(session, query="cluster_v1.rds")
    assert {row["run_id"] for row in page["current_runs"]} == {
        qc_chain[key] for key in ("cluster", "annotation", "deg")
    }
    assert "search_" + problem in {w["code"] for w in page["warnings"]}


def test_narrow_candidates_and_hidden_run(session, qc_chain, monkeypatch):
    q = qc_chain
    with session.write() as tx:
        Repository(tx.conn).update_run(q["deg"], validity="invalidated")
        session.event(tx, "synthetic_invalidation")
    original = context._score
    seen = []

    def count(texts, needles):
        seen.append(texts[2])
        return original(texts, needles)

    monkeypatch.setattr(context, "_score", count)
    result = context.get_context(session, query=q["qc"])
    assert result["current_runs"][0]["run_id"] == q["qc"]
    assert seen == [q["qc"]]
    assert not context.get_context(session, query=q["deg"])["current_runs"]
