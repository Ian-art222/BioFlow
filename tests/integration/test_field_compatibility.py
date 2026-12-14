"""Synthetic regression cases for migrated trees and numbered text documents."""

import json
from io import BytesIO

import pytest
import yaml

from bioflow.core.errors import UsageError, ValidationFailure
from bioflow.core.models import ProgressUpdateSpec
from bioflow.services import discovery, hooks, progress, token_usage
from tests.conftest import write_file


def test_numbered_documents_are_inspectable_without_editing(session):
    root = session.root
    title = "一、进度模块速览\r\n  模块   内容\r\n二、模块分析记录\r\n"
    body = "Module 1：统计\r\n保密正文\r\nModule 2: 分类\r\n"
    doc = write_file(root, "Project_Progress.txt", "\ufeff" + title + body)
    write_file(root, "Database/Project_Parameters_example.txt", "独立模板")
    params = write_file(
        root,
        "Project_Parameters.txt",
        "1. 简介\n4. 模块1：统计参数\n4.1 子模块\nsecret\n5. 模块2：分类参数\n6. 说明\n",
    )
    before = doc.read_bytes(), params.read_bytes(), session.revision
    summary = progress.inspect_progress(session)
    report = progress.inspect_parameters(session)
    for entry in (summary, report):
        assert entry["format"] == "numbered" and entry["supported"] and not entry["editable"]
        assert "保密正文" not in str(entry) and "secret" not in str(entry)
    assert [m["number"] for m in summary["module_blocks"]] == [1, 2]
    assert [m["lines"] for m in report["modules"]] == [[2], [5]]
    assert all(m["basis"] == "number" for m in report["modules"])
    mid = session.repo.modules()[0]["id"]
    with pytest.raises(ValidationFailure):
        progress.preview_progress(session, ProgressUpdateSpec(module_id=mid, section_lines=["new"]))
    with pytest.raises(ValidationFailure):
        progress.preview_parameters(session, mid, "new")
    assert (doc.read_bytes(), params.read_bytes(), session.revision) == before
    doc.write_text(title + body + "Module 01：重复\n")
    assert not progress.inspect_progress(session)["supported"]
    params.write_text("4. 模块1：甲\n5. 模块01：乙\n")
    assert progress.inspect_parameters(session)["modules"][0]["status"] == "duplicate"


def set_root(session, path):
    config = session.root / "bioflow.yaml"
    raw = yaml.safe_load(config.read_text())
    raw["directories"]["source_root"] = path
    config.write_text(yaml.safe_dump(raw, allow_unicode=True))


def test_lexical_source_root_remap_only_within_inventory(session):
    root = session.root
    write_file(
        root,
        "old/1.Script/a.R",
        'base <- "/unavailable/archive"\nsaveRDS(x,file.path(base,"old","result.rds"))',
    )
    write_file(
        root,
        "old/1.Script/b.R",
        'readRDS("/unavailable/archive/old/result.rds")\nreadRDS("/unavailable/archive2/old/result.rds")\nreadRDS("/unavailable/archive/../escape")\nreadRDS("/unavailable/archive/Database/raw.rds")',
    )
    write_file(root, "old/result.rds")
    write_file(root, "Database/raw.rds")
    assert not discovery.preview(root, session, with_runs=True)["dependencies"]
    set_root(session, "/unavailable/archive")
    report = discovery.preview(root, session, with_runs=True)
    assert len(report["dependencies"]) == 1
    assert report["dependencies"][0]["path"] == "old/result.rds"
    assert len(report["scripts"][1]["unresolved"]) == 3
    assert "/unavailable" not in str(report)
    assert "Database/raw.rds" not in str(report)


@pytest.mark.parametrize("bad", ["/", "../here", "/abs/../other", "//remote/path", "/abs/./here"])
def test_source_root_rejects_ambiguous_prefix(session, bad):
    set_root(session, bad)
    with pytest.raises(ValidationFailure):
        discovery.preview(session.root, session)


def test_codex_app_server_cumulative_is_thread_scoped(session):
    def row(tid, n):
        return {
            "method": "thread/tokenUsage/updated",
            "params": {
                "threadId": tid,
                "turnId": "turn",
                "tokenUsage": {
                    "total": {
                        "inputTokens": n,
                        "cachedInputTokens": 8,
                        "outputTokens": 21,
                        "reasoningOutputTokens": 7,
                        "totalTokens": n + 21,
                    }
                },
            },
        }

    events = [row("private-thread", 100), row("private-thread", 150), row("private-thread", 150)]
    result = hooks.consume_stream(
        session, BytesIO("\n".join(map(json.dumps, events)).encode()), session_key="client"
    )
    assert result == {"recorded": 2, "duplicates": 1, "ignored": 0}
    report = token_usage.report(session, session_key="client")
    assert report["total_tokens"] == 171 and report["uncached_input_tokens"] == 142
    assert "private-thread" not in str(session.repo.events(limit=2))
    with pytest.raises(UsageError):
        hooks.dispatch(session, row("unrelated", 250), session_key="client")
    with pytest.raises(UsageError):
        token_usage.summarize([events[0], row("another", 250)])


def test_r_multiline_literals_do_not_create_spurious_calls():
    from bioflow.core.script_io import infer_io

    text = """layout <- "
readRDS('not-an-input.rds')
"
saveRDS(x, "actual.rds")
"""
    assert [(h.line, h.role, h.path) for h in infer_io(".R", text)] == [(4, "output", "actual.rds")]
    with pytest.raises(ValueError):
        infer_io(".R", 'layout <- "unterminated\nreadRDS(x)')


def test_generic_figure_outputs_keep_status_and_script_exceptions_visible(session):
    from bioflow.services import plans, validators

    prefix = "legacy/2.Figure/Figure 3. Overview/"
    for f in ["Figure 3. Overview.pdf", "Figure 3. Legend.txt"]:
        write_file(session.root, prefix + f)
    write_file(
        session.root,
        "legacy/4.Result/history/old.R",
        'pdf("'
        + prefix
        + 'Figure 3. Overview.pdf")\nwriteLines(x,"'
        + prefix
        + 'Figure 3. Legend.txt")',
    )
    plan = discovery.scan(session.root, session, modules=["legacy"], with_runs=True, prepare=True)
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    checks = validators.validate_outputs(session)["checks"]
    locations = [c for c in checks if c["check_id"] == "artifact_location"]
    assert len(locations) == 1 and locations[0]["target"].endswith("old.R")
    assert locations[0]["status"] == "fail"
    assert not any(c["check_id"] == "figure_dpi" for c in checks)


def test_legacy_legend_must_match_figure_folder(session):
    from bioflow.services import plans, validators

    prefix = "legacy/2.Figure/Figure 12. Overview/"
    files = ["Figure 12. Overview.Legend.txt", "Figure 12. Other.Legend.txt"]
    for f in files:
        write_file(session.root, prefix + f)
    write_file(
        session.root,
        "legacy/1.Script/archive.R",
        "\n".join(f'writeLines(x,"{prefix}{name}")' for name in files),
    )
    plan = discovery.scan(session.root, session, modules=["legacy"], with_runs=True, prepare=True)
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    checks = validators.validate_outputs(session)["checks"]
    assert [c["target"] for c in checks if c["check_id"] == "artifact_location"] == [
        prefix + files[1]
    ]


def test_storage_probe_recovers_after_interrupted_write(tmp_path, capsys):
    from scripts.storage_acceptance import verify

    verify(tmp_path, files=4, workers=2, rounds=3, crash_test=True)
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["interrupted_write"] == "rolled_back"
    assert report["commits"] == 6 and report["integrity"] == "ok"
    assert not list(tmp_path.iterdir())


def test_mpi_acceptance_requires_distinct_hosts():
    from scripts.storage_acceptance import verify_ranks

    rows = [{"rank": i, "host": "one", "commits": 3, "retries": 0} for i in range(2)]
    with pytest.raises(ValueError, match="host"):
        verify_ranks(rows, workers=2, rounds=3, min_hosts=2)
    rows[1]["host"] = "two"
    assert verify_ranks(rows, workers=2, rounds=3, min_hosts=2) == ([(3, 0), (3, 0)], 2)
    rows[1]["rank"] = 0
    with pytest.raises(ValueError, match="rank"):
        verify_ranks(rows, workers=2, rounds=3, min_hosts=1)


def test_doctor_avoids_historical_plan_bodies(session, monkeypatch):
    from bioflow.services.doctor import run_doctor
    from bioflow.storage.repositories import Repository

    def forbidden(*args):
        raise AssertionError("do not inflate past scan plans")

    monkeypatch.setattr(Repository, "plans", forbidden)
    run_doctor(session)


def test_fingerprint_uses_one_metadata_lookup_and_rejects_link(tmp_path, monkeypatch):
    from pathlib import Path

    from bioflow.core.fingerprints import file_fingerprint, fingerprint_matches

    path = write_file(tmp_path, "file", "data")
    link = tmp_path / "link"
    link.symlink_to(path)
    fp = file_fingerprint(path)
    calls = []
    original = Path.stat

    def counted(self, **kwargs):
        calls.append(self)
        return original(self, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", counted)
        assert fingerprint_matches(fp, path)
        assert calls == [path]
        assert not fingerprint_matches(fp, link)


def test_replayed_receipts_never_contend_for_writer_lock(session, monkeypatch):
    row = {"id": "r1", "usage": {"input_tokens": 25, "output_tokens": 2}}
    assert token_usage.record(session, "session", row)["recorded"]

    def no_write(*args, **kwargs):
        raise AssertionError("duplicate waited for writer")

    monkeypatch.setattr(session, "write", no_write)
    assert not token_usage.record(session, "session", row)["recorded"]
    row["usage"]["output_tokens"] += 1
    with pytest.raises(UsageError, match="不一致"):
        token_usage.record(session, "session", row)
