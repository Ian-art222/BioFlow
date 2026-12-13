"""Edge cases of the service layer: refusals, warnings and derived state."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from bioflow.core.errors import ConflictError, NotFoundError, SafetyError, UsageError
from bioflow.core.models import ArtifactSpec, CheckpointSpec, FinishSpec, RunSpec
from bioflow.runtime import Session
from bioflow.services import artifacts as artifacts_service
from bioflow.services import branches as branches_service
from bioflow.services import checkpoints as checkpoints_service
from bioflow.services import cleanup as cleanup_service
from bioflow.services import context as context_service
from bioflow.services import doctor as doctor_service
from bioflow.services import modules as modules_service
from bioflow.services import nodes as nodes_service
from bioflow.services import plans as plans_service
from bioflow.services import project as project_service
from bioflow.services import validators as validators_service
from bioflow.storage.repositories import Repository
from tests.conftest import make_node, make_run, write_file


def _invalidate(session: Session, run_id: str, reason: str = "错误") -> None:
    result = nodes_service.invalidate_run(session, run_id, reason)
    plans_service.apply_plan(session, result["plan"]["id"], digest=result["plan"]["digest"])


# --------------------------------------------------------------------------- #
# modules / project
# --------------------------------------------------------------------------- #
def test_missing_module_directory_is_reported(session: Session) -> None:
    module = session.repo.module_by_relpath("2.细胞聚类")
    shutil.rmtree(session.root / "2.细胞聚类")
    with pytest.raises(ConflictError):
        modules_service.ensure_module_exists(session, module["id"])
    with pytest.raises(NotFoundError):
        modules_service.prepare_module(session, module_id=module["id"])
    report = doctor_service.run_doctor(session)
    assert report["details"]["modules"]["missing"]
    assert any("模块目录" in w for w in report["warnings"])


def test_status_rejects_unknown_module(session: Session) -> None:
    with pytest.raises(NotFoundError):
        project_service.project_status(session, module_id="nope")


def test_init_on_file_and_empty_config(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    with pytest.raises(SafetyError):
        project_service.preview_init(target)
    root = tmp_path / "empty"
    root.mkdir()
    (root / "bioflow.yaml").write_text("", encoding="utf-8")
    preview = project_service.preview_init(root)
    assert any(a["action"] == "write_empty_config" for a in preview["actions"])
    result = project_service.init_project(root, dry_run=True)
    assert result["blocked"] is False
    assert result["dry_run"] is True
    project_service.init_project(root)
    with project_service.require_session(str(root)) as opened:
        assert opened.project_id


def test_broken_policy_is_reported_by_doctor(session: Session) -> None:
    (session.root / "bioflow.yaml").write_text("- broken\n", encoding="utf-8")
    report = doctor_service.run_doctor(session)
    assert any("项目规范加载失败" in e for e in report["errors"])


# --------------------------------------------------------------------------- #
# nodes
# --------------------------------------------------------------------------- #
def test_register_rejects_bad_script_and_missing_input(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    with pytest.raises(UsageError):
        nodes_service.register_run(session, node, RunSpec(method="x", script={"path": "/abs/a.R"}))
    with pytest.raises(NotFoundError):
        nodes_service.register_run(session, node, RunSpec(method="x", inputs=[{"run_id": "ghost"}]))
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        nodes_service.register_run(session, node, RunSpec(method="x", inputs=[{"role": "input"}]))


def test_finish_with_unknown_status_and_note(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    run = nodes_service.register_run(session, node, RunSpec(method="x"))["run"]["id"]
    result = nodes_service.finish_run(
        session,
        run,
        FinishSpec(execution_status="unknown", note="未观察到退出码", evidence={"log": "x.log"}),
    )
    assert result["run"]["validity"] == "unknown"
    assert result["run"]["evidence"]["note"] == "未观察到退出码"
    # unknown can later be resolved once
    resolved = nodes_service.finish_run(session, run, FinishSpec(execution_status="interrupted"))
    assert resolved["run"]["execution_status"] == "interrupted"


def test_inspect_warns_for_invalidated_run(session: Session, qc_chain: dict) -> None:
    _invalidate(session, qc_chain["qc"], "QC 错误")
    detail = nodes_service.inspect_run(session, qc_chain["deg"])
    assert any("已失效" in w for w in detail["warnings"])
    view = nodes_service.graph_view(session, run_id=qc_chain["deg"], depth=0)
    assert [n["run_id"] for n in view["nodes"]] == [qc_chain["deg"]]


def test_register_on_invalidated_upstream_warns(session: Session, qc_chain: dict) -> None:
    _invalidate(session, qc_chain["qc"], "QC 错误")
    node = make_node(session, "2.细胞聚类", "Late")
    result = nodes_service.register_run(
        session, node, RunSpec(method="x", inputs=[{"run_id": qc_chain["harmony"]}])
    )
    assert any("已失效" in w for w in result["warnings"])
    run_id = result["run"]["id"]
    write_file(session.root, "2.细胞聚类/4.Result/late.rds")
    finished = nodes_service.finish_run(
        session,
        run_id,
        FinishSpec(execution_status="succeeded", outputs=[{"relpath": "2.细胞聚类/4.Result/late.rds"}]),
    )
    assert finished["run"]["validity"] == "unknown"
    assert any("已失效" in r for r in finished["validity_reasons"])


def test_conflicting_artifact_and_run_id(session: Session, qc_chain: dict) -> None:
    node = make_node(session, "2.细胞聚类", "Conflict")
    deg_artifact = next(
        a for a in session.repo.refs_of_run(qc_chain["deg"]) if a["ref_role"] == "output"
    )
    with pytest.raises(ConflictError):
        nodes_service.register_run(
            session,
            node,
            RunSpec(method="x", inputs=[{"run_id": qc_chain["qc"], "artifact_id": deg_artifact["id"]}]),
        )


# --------------------------------------------------------------------------- #
# artifacts
# --------------------------------------------------------------------------- #
def test_record_artifact_requires_file_and_plain_file(session: Session) -> None:
    repo = session.repo
    with pytest.raises(NotFoundError):
        artifacts_service.record_artifact(
            repo,
            root=session.root,
            bundle=session.bundle,
            relpath="1.数据质控/4.Result/absent.rds",
            kind="output",
            require_exists=True,
        )
    with pytest.raises(UsageError):
        artifacts_service.record_artifact(
            repo,
            root=session.root,
            bundle=session.bundle,
            relpath="1.数据质控",
            kind="output",
        )
    entry = artifacts_service.record_artifact(
        repo,
        root=session.root,
        bundle=session.bundle,
        relpath="1.数据质控/4.Result/later.rds",
        kind="output",
    )
    assert entry["storage_status"] == "missing"


def test_archived_artifact_is_not_refreshed(session: Session, qc_chain: dict) -> None:
    artifact = session.repo.refs_of_run(qc_chain["deg"])[0]
    with session.write() as tx:
        Repository(tx.conn).update_artifact(artifact["id"], storage_status="archived")
    assert artifacts_service.refresh_artifact_status(session, artifact["id"])["storage_status"] == "archived"
    assert artifacts_service.file_size(session.root / "nope") == 0


# --------------------------------------------------------------------------- #
# branches
# --------------------------------------------------------------------------- #
def test_create_branch_validations(session: Session, qc_chain: dict) -> None:
    with pytest.raises(UsageError):
        branches_service.create_branch(session, name="x", tips=[])
    with pytest.raises(UsageError):
        branches_service.create_branch(session, name="  ", tips=[qc_chain["qc"]])
    dry = branches_service.create_branch(
        session, name="dry", tips=[qc_chain["qc"]], dry_run=True
    )
    assert dry["dry_run"] is True
    created = branches_service.create_branch(session, name="byid", tips=[qc_chain["qc"]])
    detail = branches_service.branch_detail(session, created["branch"]["id"])
    assert detail["branch"]["name"] == "byid"
    assert detail["closure_size"] == 1
    with pytest.raises(NotFoundError):
        branches_service.branch_detail(session, "nope")


def test_accept_blockers_via_plan(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    failed = make_run(session, node, status="failed")
    branches_service.create_branch(session, name="f", tips=[failed])
    with pytest.raises(ConflictError):
        branches_service.prepare_accept(session, "f")
    with pytest.raises(ConflictError):
        branches_service.accept_branch(session, "f")


def test_prune_with_unfinished_plan_keeps_invalidated_reason(
    session: Session, qc_chain: dict
) -> None:
    _invalidate(session, qc_chain["deg"], "统计方法错误")
    branches_service.create_branch(session, name="anno", tips=[qc_chain["annotation"]])
    branches_service.create_branch(session, name="deg", tips=[qc_chain["deg"]])
    result = branches_service.prepare_prune(session, ["deg"])
    assert result["blocked"] is False
    applied = plans_service.apply_plan(
        session, result["plan"]["id"], digest=result["plan"]["digest"]
    )
    assert applied["runs_rejected"] == []  # invalidated state and reason are preserved
    run = session.repo.run(qc_chain["deg"])
    assert run["validity"] == "invalidated"
    assert "统计方法错误" in run["invalidation_reason"]


# --------------------------------------------------------------------------- #
# cleanup
# --------------------------------------------------------------------------- #
def test_restore_requires_archived_artifact(session: Session, qc_chain: dict) -> None:
    artifact = session.repo.refs_of_run(qc_chain["deg"])[0]
    with pytest.raises(ConflictError):
        cleanup_service.prepare_restore(session, [artifact["id"]])


def test_archive_scope_must_exist_and_be_enabled(session: Session, qc_chain: dict) -> None:
    with pytest.raises(NotFoundError):
        cleanup_service.collect_archive_candidates(session, branch_names=["ghost"])
    branches_service.create_branch(session, name="deg", tips=[qc_chain["deg"]])
    assert cleanup_service.prepare_archive(session, branch_names=["deg"])["items"]
    config = session.root / "bioflow.yaml"
    config.write_text(
        config.read_text(encoding="utf-8").replace("archive_enabled: true", "archive_enabled: false"),
        encoding="utf-8",
    )
    session.close()
    restricted = Session.open(project=str(session.root))
    try:
        with pytest.raises(SafetyError):
            cleanup_service.prepare_archive(restricted, branch_names=["deg"])
    finally:
        restricted.close()


def test_trash_usage_counts_files(session: Session) -> None:
    assert cleanup_service.trash_usage(session)["files"] == 0
    trash = session.root / ".bioflow" / "trash" / "plan" / "a"
    trash.mkdir(parents=True)
    (trash / "f.bin").write_bytes(b"12345")
    usage = cleanup_service.trash_usage(session)
    assert usage == {"path": str(session.root / ".bioflow" / "trash"), "files": 1, "bytes": 5}
    assert cleanup_service.disk_free_bytes(session.root) >= 0


# --------------------------------------------------------------------------- #
# checkpoints / context / doctor / validators
# --------------------------------------------------------------------------- #
def test_checkpoint_with_dangling_references(session: Session, qc_chain: dict) -> None:
    saved = checkpoints_service.save_checkpoint(
        session,
        CheckpointSpec(
            session_key="dangling",
            task="t",
            branch_id=branches_service.create_branch(
                session, name="b", tips=[qc_chain["qc"]]
            )["branch"]["id"],
            run_ids=[qc_chain["qc"]],
            artifact_ids=[session.repo.refs_of_run(qc_chain["qc"])[0]["id"]],
        ),
    )
    import sqlite3

    raw = sqlite3.connect(str(session.root / ".bioflow" / "state.sqlite"))
    raw.execute("PRAGMA foreign_keys = OFF")  # simulate loss/corruption of a record
    raw.execute("DELETE FROM runs WHERE id = ?", (qc_chain["qc"],))
    raw.commit()
    raw.close()
    view = checkpoints_service.show_checkpoint(session, checkpoint_id=saved["id"])
    assert any("已不存在" in w for w in view["warnings"])
    with pytest.raises(NotFoundError):
        session.repo.checkpoint("ghost")


def test_context_scopes_and_warnings(session: Session, qc_chain: dict) -> None:
    branch = branches_service.create_branch(session, name="deg", tips=[qc_chain["deg"]])["branch"]
    scoped = context_service.get_context(session, branch_id=branch["id"])
    assert scoped["project_summary"]["branch"]["name"] == "deg"
    assert {r["node"] for r in scoped["current_runs"]} == {"QC", "Harmony", "Cluster", "DEG"}
    module = session.repo.module_by_relpath("2.细胞聚类")
    by_module = context_service.get_context(session, module_id=module["id"])
    assert all(r["module"] == "2.细胞聚类" for r in by_module["current_runs"])
    incomplete = make_node(session, "2.细胞聚类", "Incomplete")
    nodes_service.register_run(
        session,
        incomplete,
        RunSpec(method="x", inputs=[{"relpath": "2.细胞聚类/4.Result/unknown.rds"}]),
    )
    ctx = context_service.get_context(session, include_history=True)
    assert any(w["code"] == "incomplete_dependencies" for w in ctx["warnings"])


def test_doctor_warns_about_unfinished_runs(session: Session) -> None:
    node = make_node(session, "1.数据质控", "Running")
    nodes_service.register_run(session, node, RunSpec(method="x"))
    report = doctor_service.run_doctor(session)
    assert report["details"]["unfinished_runs"]
    assert any("registered/running" in w for w in report["warnings"])


def test_validator_format_failures(session: Session) -> None:
    write_file(session.root, "1.数据质控/2.Figure/bad.png", "png")
    write_file(session.root, "1.数据质控/3.Table/bad.csv", "csv")
    artifacts_service.register_artifact(
        session, ArtifactSpec(relpath="1.数据质控/2.Figure/bad.png", kind="figure")
    )
    artifacts_service.register_artifact(
        session, ArtifactSpec(relpath="1.数据质控/3.Table/bad.csv", kind="table")
    )
    (session.root / "1.数据质控/2.Figure/bad.png").unlink()
    report = validators_service.validate_outputs(session)
    statuses = {(c["check_id"], c["status"]) for c in report["checks"]}
    assert ("artifact_exists", "fail") in statuses
    assert ("table_format", "fail") in statuses
    assert report["summary"]["manual"] >= 1
