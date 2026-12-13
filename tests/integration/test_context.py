from __future__ import annotations

from bioflow.core.models import CheckpointSpec
from bioflow.runtime import Session
from bioflow.services import checkpoints as checkpoints_service
from bioflow.services import context as context_service
from bioflow.services import nodes as nodes_service
from bioflow.services import plans as plans_service


def _invalidate(session: Session, run_id: str, reason: str = "方法错误") -> None:
    result = nodes_service.invalidate_run(session, run_id, reason)
    plans_service.apply_plan(session, result["plan"]["id"], digest=result["plan"]["digest"])


def test_default_context_excludes_invalidated(session: Session, qc_chain: dict) -> None:
    _invalidate(session, qc_chain["qc"])
    ctx = context_service.get_context(session)
    run_ids = {r["run_id"] for r in ctx["current_runs"]}
    assert qc_chain["qc"] not in run_ids
    assert qc_chain["deg"] not in run_ids
    assert any(w["code"] == "historic_objects_hidden" for w in ctx["warnings"])
    assert ctx["history_included"] is False


def test_history_mode_labels_status(session: Session, qc_chain: dict) -> None:
    _invalidate(session, qc_chain["qc"], "QC 阈值不合理")
    ctx = context_service.get_context(session, include_history=True, query="QC")
    historic = {r["run_id"]: r for r in ctx.get("historic_runs", [])}
    assert qc_chain["qc"] in historic
    assert historic[qc_chain["qc"]]["invalidation_reason"]
    assert ctx["history_included"] is True


def test_context_query_matches_chinese_node_name(session: Session, qc_chain: dict) -> None:
    ctx = context_service.get_context(session, query="聚类")
    names = [r["node"] for r in ctx["current_runs"]]
    assert "Cluster" in names


def test_context_budget_truncates(session: Session, qc_chain: dict) -> None:
    ctx = context_service.get_context(session, max_chars=800, top_k=5)
    assert ctx["truncated"] is True
    assert any(w["code"] == "truncated" for w in ctx["warnings"])


def test_context_marks_missing_artifact(session: Session, qc_chain: dict) -> None:
    (session.root / "2.细胞聚类/4.Result/cca_missing.rds").exists()
    ctx = context_service.get_context(session, query="DEG")
    assert ctx["current_runs"]
    assert all("exists" in a for a in ctx["current_artifacts"])


def test_checkpoint_warns_about_invalid_run(session: Session, qc_chain: dict) -> None:
    checkpoints_service.save_checkpoint(
        session,
        CheckpointSpec(
            session_key="s1",
            task="完成聚类注释",
            module_id=qc_chain["node_qc"] and None,
            run_ids=[qc_chain["cluster"]],
        ),
    )
    _invalidate(session, qc_chain["qc"])
    view = checkpoints_service.show_checkpoint(session)
    assert view is not None
    assert any("不能继续用作有效依据" in w for w in view["warnings"])


def test_checkpoint_does_not_touch_formal_progress(session: Session, qc_chain: dict) -> None:
    before = set(p.name for p in session.root.iterdir())
    checkpoints_service.save_checkpoint(session, CheckpointSpec(session_key="s2", task="测试"))
    after = set(p.name for p in session.root.iterdir())
    assert "Project_Progress.txt" not in after - before


def test_resume_session_returns_live_input_availability_without_writing(session: Session, qc_chain: dict) -> None:
    checkpoints_service.save_checkpoint(
        session, CheckpointSpec(session_key="work", task="Resume Harmony", run_ids=[qc_chain["harmony"]]),
    )
    _invalidate(session, qc_chain["qc"])
    revision = session.revision
    view = checkpoints_service.resume_session(session, session_key="work")
    run = view["runs"][0]
    assert run["validity"] == "invalidated"
    assert run["inputs"][0]["producing_run_id"] == qc_chain["qc"]
    assert run["inputs"][0]["unavailable_reason"] == "producer_unusable"
    assert view["next_steps"] == []
    assert session.revision == revision
    assert checkpoints_service.resume_session(session, session_key="unknown-task") is None
