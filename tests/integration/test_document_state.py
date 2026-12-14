from bioflow.core.models import ProgressUpdateSpec
from bioflow.services import context, doctor, nodes, plans, progress, project
from tests.conftest import write_file


def _apply(session, prepared):
    record = prepared["plan"]
    plans.apply_plan(session, record["id"], digest=record["digest"])


def _progress(session):
    return write_file(
        session.root,
        "Project_Progress.txt",
        "# 进度模块速览\n- 1.数据质控：已有\n# 模块分析记录\n## 1.数据质控\n旧\n## 2.细胞聚类\n保留\n",
    )


def _codes(result):
    return {item["code"] for item in result["warnings"]}


def test_document_state_detects_changed_and_missing_files(session):
    path = _progress(session)
    mid = session.repo.modules()[0]["id"]
    _apply(
        session,
        progress.prepare_progress_update(
            session, ProgressUpdateSpec(module_id=mid, section_lines=["本次确认"])
        ),
    )
    revision = session.revision
    info = project.project_status(session)["documents"]["progress"]
    assert info["integrity"] == "match" and not info["stale"]
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    changed = path.read_bytes()
    state = project.project_status(session)
    assert state["documents"]["progress"]["integrity"] == "modified"
    assert state["documents"]["progress"]["stale"]
    assert "formal_document_modified" in _codes(state)
    assert "formal_document_modified" in _codes(context.get_context(session, compact=True))
    assert doctor.run_doctor(session)["details"]["documents"]["progress"]["integrity"] == "modified"
    assert path.read_bytes() == changed
    path.unlink()
    assert "formal_document_missing" in _codes(project.project_status(session))
    assert "formal_document_missing" in _codes(context.get_context(session))
    assert not path.exists() and session.revision == revision


def test_invalidation_alert_survives_unrelated_events_and_tracks_modules(session, qc_chain):
    _progress(session)
    first, second = [m["id"] for m in session.repo.modules()]
    _apply(session, nodes.invalidate_run(session, qc_chain["qc"], "synthetic"))
    invalidation = session.revision
    with session.write() as tx:
        for _ in range(205):
            session.event(tx, "synthetic_activity")
    state = project.project_status(session)
    assert state["documents"]["possibly_stale"]
    assert set(state["documents"]["progress"]["pending_modules"]) == {first, second}
    warning = next(w for w in state["warnings"] if w["code"] == "formal_documents_may_be_stale")
    assert warning["since_revision"] == invalidation
    _apply(
        session,
        progress.prepare_progress_update(
            session, ProgressUpdateSpec(module_id=first, summary_line="待复核")
        ),
    )
    assert set(project.project_status(session)["documents"]["progress"]["pending_modules"]) == {
        first,
        second,
    }
    for mid in [first, second]:
        _apply(
            session,
            progress.prepare_progress_update(
                session,
                ProgressUpdateSpec(module_id=mid, section_lines=["已复核旧结果"], append=True),
            ),
        )
        if mid == first:
            assert project.project_status(session)["documents"]["progress"]["pending_modules"] == [
                second
            ]
            assert "formal_documents_may_be_stale" in _codes(context.get_context(session))
    assert "formal_documents_may_be_stale" not in _codes(project.project_status(session))
    assert "formal_documents_may_be_stale" not in _codes(context.get_context(session))


def test_status_never_follows_document_symlink(session):
    target = write_file(session.root, "Database/RawData/secret.txt", "synthetic")
    (session.root / "Project_Parameters.txt").symlink_to(target)
    status = project.project_status(session)
    info = status["documents"]["parameters"]
    assert info["integrity"] == "unsafe" and "size" not in info
    assert "formal_document_unsafe" in _codes(status)


def test_summary_with_identical_body_cannot_clear_warning(session, qc_chain):
    _progress(session)
    first = session.repo.modules()[0]["id"]
    _apply(session, nodes.invalidate_run(session, qc_chain["qc"], "synthetic"))
    _apply(
        session,
        progress.prepare_progress_update(
            session,
            ProgressUpdateSpec(module_id=first, summary_line="更新速览", section_lines=["旧"]),
        ),
    )
    info = project.project_status(session)["documents"]["progress"]
    assert first in info["pending_modules"]


def test_large_parameter_document_skips_automatic_hash(session):
    mid = session.repo.modules()[0]["id"]
    path = write_file(session.root, "Project_Parameters.txt", "## 1.数据质控\n旧\n")
    write_file(session.root, "Database/Project_Parameters_example.txt", "# 参数")
    _apply(session, progress.preview_parameters(session, mid, "参数记录", prepare=True))
    with path.open("ab") as stream:
        stream.truncate(4 * 1024 * 1024 + 1)
    state = project.project_status(session)
    assert state["documents"]["parameters"]["integrity"] == "oversize"
    assert "formal_document_oversize" in _codes(state)
