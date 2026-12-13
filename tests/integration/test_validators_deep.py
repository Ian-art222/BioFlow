"""FR-19: deep validators inspect only registered, small-enough files."""

from __future__ import annotations

import shutil

import pytest

from bioflow.core.models import ArtifactKind, ArtifactSpec
from bioflow.runtime import Session
from bioflow.services import artifacts as artifacts_service
from bioflow.services import validators as validators_service
from tests.conftest import make_node, make_run


def _checks(session: Session, run_id: str) -> dict[str, dict]:
    result = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    return {c["check_id"]: c for c in result["checks"]}


def _register(session: Session, run_id: str, relpath: str, kind: ArtifactKind) -> None:
    path = session.root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("placeholder", encoding="utf-8")
    artifacts_service.register_artifact(
        session,
        ArtifactSpec(relpath=relpath, kind=kind, producing_run_id=run_id),
    )


@pytest.fixture
def run_id(session: Session) -> str:
    node = make_node(session, "1.数据质控", "QC")
    return make_run(session, node, outputs=[])


def test_python_syntax_pass_and_fail(session: Session, run_id: str) -> None:
    good = session.root / "1.数据质控/1.Script/01.Script-good.py"
    good.parent.mkdir(parents=True, exist_ok=True)
    good.write_text("x = 1\n", encoding="utf-8")
    bad = session.root / "1.数据质控/1.Script/02.Script-bad.py"
    bad.write_text("def broken(:\n", encoding="utf-8")
    _register(session, run_id, "1.数据质控/1.Script/01.Script-good.py", ArtifactKind.SCRIPT)
    _register(session, run_id, "1.数据质控/1.Script/02.Script-bad.py", ArtifactKind.SCRIPT)
    checks = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    by_target = {c["target"]: c for c in checks["checks"] if c["check_id"] == "script_syntax"}
    assert by_target["1.数据质控/1.Script/01.Script-good.py"]["status"] == "pass"
    assert by_target["1.数据质控/1.Script/02.Script-bad.py"]["status"] == "fail"


@pytest.mark.skipif(shutil.which("Rscript") is None, reason="Rscript not installed")
def test_r_syntax_pass_and_fail(session: Session, run_id: str) -> None:
    good = session.root / "1.数据质控/1.Script/03.Script-good.R"
    good.parent.mkdir(parents=True, exist_ok=True)
    good.write_text("x <- 1\n", encoding="utf-8")
    bad = session.root / "1.数据质控/1.Script/04.Script-bad.R"
    bad.write_text("f <- function( {\n", encoding="utf-8")
    _register(session, run_id, "1.数据质控/1.Script/03.Script-good.R", ArtifactKind.SCRIPT)
    _register(session, run_id, "1.数据质控/1.Script/04.Script-bad.R", ArtifactKind.SCRIPT)
    checks = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    by_target = {c["target"]: c for c in checks["checks"] if c["check_id"] == "script_syntax"}
    assert by_target["1.数据质控/1.Script/03.Script-good.R"]["status"] == "pass"
    assert by_target["1.数据质控/1.Script/04.Script-bad.R"]["status"] == "fail"


def test_shell_syntax(session: Session, run_id: str) -> None:
    good = session.root / "1.数据质控/1.Script/05.Script-good.sh"
    good.parent.mkdir(parents=True, exist_ok=True)
    good.write_text("echo hi\n", encoding="utf-8")
    bad = session.root / "1.数据质控/1.Script/06.Script-bad.sh"
    bad.write_text("if then\n", encoding="utf-8")
    _register(session, run_id, "1.数据质控/1.Script/05.Script-good.sh", ArtifactKind.SCRIPT)
    _register(session, run_id, "1.数据质控/1.Script/06.Script-bad.sh", ArtifactKind.SCRIPT)
    result = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    by_target = {c["target"]: c for c in result["checks"] if c["check_id"] == "script_syntax"}
    assert by_target["1.数据质控/1.Script/05.Script-good.sh"]["status"] == "pass"
    assert by_target["1.数据质控/1.Script/06.Script-bad.sh"]["status"] == "fail"


def test_tiff_dpi(session: Session, run_id: str) -> None:
    Image = pytest.importorskip("PIL.Image")
    for name, dpi in (("01.Script-good.tif", 300), ("02.Script-bad.tif", 72)):
        path = session.root / "1.数据质控/2.Figure" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        image = Image.new("RGB", (30, 30), "white")
        image.save(path, dpi=(dpi, dpi))
        _register(session, run_id, f"1.数据质控/2.Figure/{name}", ArtifactKind.FIGURE)
    result = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    by_target = {c["target"]: c for c in result["checks"] if c["check_id"] == "figure_dpi"}
    assert by_target["1.数据质控/2.Figure/01.Script-good.tif"]["status"] == "pass"
    assert by_target["1.数据质控/2.Figure/02.Script-bad.tif"]["status"] == "fail"
    assert by_target["1.数据质控/2.Figure/02.Script-bad.tif"]["evidence"]["dpi_x"] == 72


def test_pdf_font_size(session: Session, run_id: str) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    path = session.root / "1.数据质控/2.Figure/03.Script-small.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "tiny text", fontsize=4, fontname="helv")
    document.save(path)
    document.close()
    _register(session, run_id, "1.数据质控/2.Figure/03.Script-small.pdf", ArtifactKind.FIGURE)
    result = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    dpi_check = next(c for c in result["checks"] if c["check_id"] == "figure_dpi")
    assert dpi_check["status"] == "fail"
    assert dpi_check["evidence"]["min_pt"] < 6


def test_xlsx_style(session: Session, run_id: str) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from openpyxl.styles import Font

    good = session.root / "1.数据质控/3.Table/01-table-good.xlsx"
    good.parent.mkdir(parents=True, exist_ok=True)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet["A1"] = "Table 1. Synthetic summary"
    sheet["A1"].font = Font(name="Times New Roman", size=12)
    workbook.save(good)
    bad = session.root / "1.数据质控/3.Table/02-table-bad.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet["A1"] = "bad"
    sheet["A1"].font = Font(name="Calibri", size=11)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = "A1:B2"
    workbook.save(bad)
    _register(session, run_id, "1.数据质控/3.Table/01-table-good.xlsx", ArtifactKind.TABLE)
    _register(session, run_id, "1.数据质控/3.Table/02-table-bad.xlsx", ArtifactKind.TABLE)
    result = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    checks = [c for c in result["checks"] if c["target"].endswith("02-table-bad.xlsx")]
    assert {c["check_id"] for c in checks} >= {
        "table_font",
        "table_freeze_panes",
        "table_auto_filter",
    }
    assert all(c["status"] == "fail" for c in checks if c["check_id"] in {
        "table_font",
        "table_freeze_panes",
        "table_auto_filter",
    })
    good_checks = [c for c in result["checks"] if c["target"].endswith("01-table-good.xlsx")]
    assert all(
        c["status"] == "pass"
        for c in good_checks
        if c["check_id"] in {"table_font", "table_freeze_panes", "table_auto_filter"}
    )


def test_location_warning(session: Session, run_id: str) -> None:
    path = session.root / "1.数据质控/loose.rds"
    path.write_text("x", encoding="utf-8")
    artifacts_service.register_artifact(
        session,
        ArtifactSpec(relpath="1.数据质控/loose.rds", kind=ArtifactKind.OUTPUT,
                     producing_run_id=run_id),
    )
    result = validators_service.validate_outputs(session, run_id=run_id)
    location = next(c for c in result["checks"] if c["check_id"] == "artifact_location")
    assert location["status"] == "fail"


def test_tiff_without_dpi_is_warning(session: Session, run_id: str) -> None:
    Image = pytest.importorskip("PIL.Image")
    path = session.root / "1.数据质控/2.Figure/04.Script-nodpi.tif"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (10, 10), "white").save(path)
    _register(session, run_id, "1.数据质控/2.Figure/04.Script-nodpi.tif",
              ArtifactKind.FIGURE)
    result = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    check = next(c for c in result["checks"] if c["check_id"] == "figure_dpi")
    assert check["status"] == "warning"


def test_scanned_pdf_is_manual_not_pass(session: Session, run_id: str) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    path = session.root / "1.数据质控/2.Figure/05.Script-blank.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = pymupdf.open()
    document.new_page()
    document.save(path)
    document.close()
    _register(session, run_id, "1.数据质控/2.Figure/05.Script-blank.pdf",
              ArtifactKind.FIGURE)
    result = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    check = next(c for c in result["checks"] if c["check_id"] == "figure_dpi")
    assert check["status"] == "manual"


def test_missing_rscript_degrades_to_manual(
    session: Session, run_id: str, monkeypatch
) -> None:
    from bioflow.services import validators as module

    path = session.root / "1.数据质控/1.Script/07.Script-check.R"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x <- 1\n", encoding="utf-8")
    _register(session, run_id, "1.数据质控/1.Script/07.Script-check.R",
              ArtifactKind.SCRIPT)
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    result = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    check = next(
        c for c in result["checks"]
        if c["check_id"] == "script_syntax" and c["target"].endswith("07.Script-check.R")
    )
    assert check["status"] == "manual"


def test_missing_pillow_degrades_to_manual(
    session: Session, run_id: str, monkeypatch
) -> None:
    Image = pytest.importorskip("PIL.Image")
    import sys

    path = session.root / "1.数据质控/2.Figure/06.Script-no-pillow.tif"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (10, 10), "white").save(path, dpi=(300, 300))
    _register(session, run_id, "1.数据质控/2.Figure/06.Script-no-pillow.tif",
              ArtifactKind.FIGURE)
    monkeypatch.setitem(sys.modules, "PIL", None)
    result = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    check = next(c for c in result["checks"] if c["check_id"] == "figure_dpi")
    assert check["status"] == "manual"
    assert "Pillow" in check["message"]


def test_missing_pymupdf_degrades_to_manual(
    session: Session, run_id: str, monkeypatch
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    import sys

    path = session.root / "1.数据质控/2.Figure/07.Script-no-pymupdf.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = pymupdf.open()
    document.new_page()
    document.save(path)
    document.close()
    _register(session, run_id, "1.数据质控/2.Figure/07.Script-no-pymupdf.pdf",
              ArtifactKind.FIGURE)
    monkeypatch.setitem(sys.modules, "pymupdf", None)
    monkeypatch.setitem(sys.modules, "fitz", None)
    result = validators_service.validate_outputs(session, run_id=run_id, deep=True)
    check = next(c for c in result["checks"] if c["check_id"] == "figure_dpi")
    assert check["status"] == "manual"
    assert "PyMuPDF" in check["message"]


def test_figure_bundle(session: Session, run_id: str) -> None:
    base = "1.数据质控/2.Figure/Figure 1. Overview/"
    _register(session, run_id, base + "Figure 1. Overview.R", ArtifactKind.SCRIPT)
    _register(session, run_id, base + "Figure 1. Overview.pdf", ArtifactKind.FIGURE)
    checks = validators_service.validate_outputs(session, run_id=run_id)["checks"]
    assert not any(c["check_id"] in {"artifact_location", "script_naming"} and c["status"] != "pass"
                   for c in checks)
    bundle = next(c for c in checks if c["check_id"] == "figure_bundle")
    assert bundle["status"] == "warning"
    for name in ("Figure 1. Overview.tif", "Figure 1. Legend.txt"):
        (session.root / base / name).write_text("placeholder")
    checks = validators_service.validate_outputs(session, run_id=run_id)["checks"]
    assert next(c for c in checks if c["check_id"] == "figure_bundle")["status"] == "pass"
