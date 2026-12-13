from __future__ import annotations

from pathlib import Path

from bioflow.core.models import ArtifactSpec
from bioflow.runtime import Session
from bioflow.services import artifacts as artifacts_service
from bioflow.services import doctor as doctor_service
from bioflow.services import validators as validators_service
from tests.conftest import make_node, make_run, write_file


def test_doctor_clean_project(session: Session, qc_chain: dict) -> None:
    result = doctor_service.run_doctor(session)
    assert result["errors"] == []
    assert result["details"]["database"]["integrity_problems"] == []
    assert "search_index" in result["details"]


def test_doctor_detects_missing_artifact(session: Session, qc_chain: dict) -> None:
    (session.root / "2.细胞聚类/4.Result/deg_v1.csv").unlink()
    result = doctor_service.run_doctor(session)
    assert any("缺失" in e for e in result["errors"])
    assert result["details"]["artifacts"]["missing"]


def test_doctor_detects_fingerprint_drift(session: Session, qc_chain: dict) -> None:
    (session.root / "2.细胞聚类/4.Result/deg_v1.csv").write_text("overwritten", encoding="utf-8")
    result = doctor_service.run_doctor(session)
    assert result["details"]["artifacts"]["fingerprint_drift"]


def test_backup_creates_file(session: Session, tmp_path: Path) -> None:
    target = tmp_path / "backup.sqlite"
    result = doctor_service.backup_database(session, target)
    assert target.exists()
    assert result["bytes"] > 0


def test_validate_reports_manual_items(session: Session) -> None:
    node = make_node(session, "1.数据质控", "Figure")
    make_run(
        session,
        node,
        outputs=["1.数据质控/2.Figure/umap.pdf", "1.数据质控/3.Table/markers.xlsx"],
    )
    # mark them as figure/table artifacts
    for artifact in session.repo.artifacts():
        if artifact["relpath"].endswith(".pdf"):
            artifacts_service.register_artifact(
                session,
                ArtifactSpec(relpath=artifact["relpath"], kind="figure"),
            )
        if artifact["relpath"].endswith(".xlsx"):
            artifacts_service.register_artifact(
                session,
                ArtifactSpec(relpath=artifact["relpath"], kind="table"),
            )
    report = validators_service.validate_outputs(session)
    statuses = {c["status"] for c in report["checks"]}
    assert "manual" in statuses
    assert report["summary"]["manual"] >= 2


def test_validate_flags_bad_script_name(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    write_file(session.root, "1.数据质控/1.Script/badname.R", "# x\n")
    make_run(
        session,
        node,
        outputs=["1.数据质控/4.Result/qc.rds"],
        script="1.数据质控/1.Script/badname.R",
    )
    report = validators_service.validate_outputs(session)
    naming = [c for c in report["checks"] if c["check_id"] == "script_naming"]
    assert naming and naming[0]["status"] == "warning"
