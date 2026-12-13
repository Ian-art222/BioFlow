"""FR-20: FTS5 index is an optimisation; live status always wins."""

from __future__ import annotations

from bioflow.runtime import Session
from bioflow.services import checkpoints as checkpoints_service
from bioflow.services import context as context_service
from bioflow.services import index as index_service
from bioflow.services import nodes as nodes_service
from bioflow.services import plans as plans_service
from tests.conftest import make_node, make_run


def _project_with_run(session: Session, method: str = "Harmony整合分析") -> tuple[str, str]:
    node = make_node(session, "1.数据质控", "QC")
    run = make_run(session, node, method=method, params={"note": "线粒体比例过滤"},
                   outputs=["1.数据质控/4.Result/qc.rds"])
    return node, run


def test_index_is_built_on_writes_and_used_by_context(session: Session) -> None:
    _, run = _project_with_run(session)
    stats = index_service.stats(session)
    assert stats["fts_available"] is True
    assert stats["documents"]["run"] >= 1
    hits = index_service.search(session, "线粒体比例")
    assert any(h["source_id"] == run for h in hits)

    ctx = context_service.get_context(session, query="线粒体比例")
    assert run in [r["run_id"] for r in ctx["current_runs"]]


def test_short_query_falls_back_to_like(session: Session) -> None:
    _, run = _project_with_run(session, method="QC验证")
    hits = index_service.search(session, "验证")
    assert any(h["source_id"] == run for h in hits)
    ctx = context_service.get_context(session, query="验证")
    assert run in [r["run_id"] for r in ctx["current_runs"]]


def test_stale_index_cannot_resurrect_invalidated_run(session: Session) -> None:
    _, run = _project_with_run(session)
    prepared = nodes_service.invalidate_run(session, run, "方法错误")
    plans_service.apply_plan(
        session, prepared["plan"]["id"], digest=prepared["plan"]["digest"]
    )
    ctx = context_service.get_context(session, query="线粒体比例")
    assert run not in [r["run_id"] for r in ctx["current_runs"]]
    history = context_service.get_context(
        session, query="线粒体比例", include_history=True
    )
    assert history["current_runs"] == []
    assert history["current_artifacts"] == []
    assert run in [r["run_id"] for r in history["historic_runs"]]


def test_rebuild_repairs_missing_documents(session: Session) -> None:
    _, run = _project_with_run(session)
    with session.write(bump_revision=False) as tx:
        tx.conn.execute("DELETE FROM context_fts")
        tx.conn.execute("DELETE FROM context_docs")
    assert index_service.search(session, "线粒体比例") == []
    rebuilt = index_service.rebuild(session)
    assert rebuilt["documents"]["run"] >= 1
    hits = index_service.search(session, "线粒体比例")
    assert any(h["source_id"] == run for h in hits)


def test_rebuild_includes_checkpoints(session: Session) -> None:
    _, run = _project_with_run(session)
    from bioflow.core.models import CheckpointSpec

    checkpoint = checkpoints_service.save_checkpoint(
        session,
        CheckpointSpec(task="继续检查线粒体阈值", run_ids=[run]),
    )
    rebuilt = index_service.rebuild(session)
    assert rebuilt["documents"]["checkpoint"] >= 1
    hits = index_service.search(session, "线粒体阈值")
    assert any(h["source_id"] == checkpoint["id"] for h in hits)


def test_tokenizer_is_inferred_when_meta_missing(session: Session) -> None:
    _project_with_run(session)
    with session.write(bump_revision=False) as tx:
        tx.conn.execute("DELETE FROM context_index_meta WHERE key = 'tokenizer'")
    stats = index_service.stats(session)
    assert stats["tokenizer"] in {"trigram", "unicode61"}


def test_query_with_quotes_is_safe(session: Session) -> None:
    _project_with_run(session)
    assert index_service.search(session, '" OR 1=1 --') == []


def test_index_reports_stale(session: Session) -> None:
    _project_with_run(session)
    index_service.rebuild(session)
    stats = index_service.stats(session)
    assert stats["stale"] is False

    with session.write() as tx:  # a state write that did not touch the index
        tx.conn.execute("UPDATE project_meta SET name = name")
    assert index_service.stats(session)["stale"] is True


def test_refresh_helpers_ignore_missing_objects(session: Session) -> None:
    with session.write() as tx:
        index_service.refresh_run(tx, "missing-run")
        index_service.refresh_artifact(tx, "missing-artifact")
        index_service.refresh_checkpoint(tx, "missing-checkpoint")
    assert index_service.stats(session)["fts_available"] is True
