"""Release gate counterexamples. Temporary plain text only."""

import os

import pytest

from bioflow.core import fingerprints
from bioflow.core.models import CheckpointSpec
from bioflow.services import artifacts, branches, checkpoints, eligibility, recovery
from tests.integration.test_rc2_scope import output


def test_same_inode_changed_digest(session):
    a = output(session)
    b = output(session, "b", [a])
    branches.create_branch(session, name="both", tips=[b])
    aid = session.repo.refs_of_run(a)[0]["id"]
    checkpoints.save_checkpoint(
        session, CheckpointSpec(task="text", run_ids=[a, b], artifact_ids=[aid])
    )
    path = session.root / "1.数据质控/a.tsv"
    stat = path.stat()
    rev = session.revision
    assert branches.list_branches(session)[0]["usable"]
    path.write_bytes(b"Z" * stat.st_size)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert stat.st_ino == path.stat().st_ino
    assert recovery.scan(session)["items"][0]["kind"] == "fingerprint_drift"
    checks = eligibility.assess_runs(session, {a, b})
    assert not checks[a]["reusable"] and not checks[b]["reusable"]
    assert not branches.list_branches(session)[0]["usable"]
    full = checkpoints.resume_session(session, session_key="default")
    memory = checkpoints.resume_session(session, session_key="default", detail="memory")
    assert full["warnings"] and not memory["artifacts"][0]["available"]
    from bioflow.services import handoff

    assert not any(r["usable"] for r in memory["runs"] + handoff.brief(session)["focus"])
    assert not any(r["usable"] for r in checkpoints.show_checkpoint(session)["runs"])
    assert session.revision == rev


@pytest.mark.parametrize("name,size", [("x.txt", 65537), ("x.bam", 3)])
def test_unchecked_digest_is_not_proof(session, monkeypatch, name, size):
    path = session.root / name
    path.write_bytes(b"Z" * size)
    artifact = dict(
        relpath=name,
        fingerprint=fingerprints.file_fingerprint(path, strong=True),
        storage_status="present",
    )

    def fail(*_):
        pytest.fail("unexpected digest read")

    monkeypatch.setattr(fingerprints, "sha256_file", fail)
    assert artifacts.artifact_availability(session.root, artifact) == (True, "digest_unverified")


@pytest.mark.parametrize("restore", [False, True])
def test_registered_crash_only_closes_plan(session, restore):
    import multiprocessing

    from bioflow.services import cleanup, plans
    from tests.integration.test_rc2_files import interrupt

    p = cleanup.prepare_archive(session, run_ids=[output(session)])
    plan = p["plan"]
    if restore:
        plans.apply_plan(session, plan["id"], digest=plan["digest"])
        plan = cleanup.prepare_restore(session, [p["items"][0]["artifact_id"]])["plan"]
    child = multiprocessing.get_context("spawn").Process(
        target=interrupt, args=(session.root, plan, "registered")
    )
    child.start()
    child.join(20)
    assert child.exitcode == 77
    before = len(session.repo.events(limit=-1))
    recovery.apply(session)
    assert session.repo.plan(plan["id"])["status"] == "applied"
    assert not any(
        e["action"] == "recovery_registration_completed" for e in session.repo.events(limit=-1)
    )
    assert len(session.repo.events(limit=-1)) > before
    revision = session.revision
    assert recovery.apply(session)["status"] == "noop"
    assert session.revision == revision


def test_distinct_handoff_pending_review(session):
    from bioflow.core.models import DecisionSpec
    from bioflow.services import decisions, handoff

    rid = output(session)

    def create(key):
        return checkpoints.save_checkpoint(
            session,
            CheckpointSpec(task="same", task_action="create", session_key=key, run_ids=[rid]),
        )["task"]

    other = create("old")
    task = create("current")
    suggestion = decisions.propose(
        session, DecisionSpec(task_id=task["task_id"], run_id=rid, reason="inspect")
    )
    rev = session.revision
    cp = handoff.brief(session)["checkpoint"]
    assert cp["task_id"] == task["task_id"] != other["task_id"]
    assert cp["step_id"] == task["step_id"]
    for detail in ("full", "memory"):
        read = checkpoints.resume_session(session, session_key="current", detail=detail)
        assert read["pending_decision"]["id"] == suggestion["id"]
        assert "pending_human_review" in read["decision_review"] and "decision" not in read
        old = checkpoints.resume_session(session, session_key="old", detail=detail)
        assert "pending_decision" not in old
    assert session.revision == rev


def test_missing_script_blocks_memory(session, qc_chain):
    aid = next(
        a["id"] for a in session.repo.refs_of_run(qc_chain["deg"]) if a["ref_role"] == "output"
    )
    checkpoints.save_checkpoint(
        session, CheckpointSpec(task="review", run_ids=[qc_chain["qc"]], artifact_ids=[aid])
    )
    result = checkpoints.resume_session(session, session_key="default", detail="memory")
    assert not result["runs"][0]["usable"]
    assert result["runs"][0]["review_reasons"]
    assert result["artifacts"][0]["available"]  # File itself is unchanged.
    assert not result["artifacts"][0]["reusable"]
    assert "upstream_needs_review" in result["artifacts"][0]["review_reasons"]


def test_impact_equal_metadata(session):
    from bioflow.services import discovery, overview

    rid = output(session)
    child = output(session, "b", [rid])
    path = session.root / "1.数据质控/a.tsv"
    old = path.stat()
    assert not discovery.changes(session)["changes"]
    rev = session.revision
    path.write_bytes(b"X" * old.st_size)
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert discovery.changes(session)["changes"] == [
        {"path": "1.数据质控/a.tsv", "status": "modified"}
    ]
    assert set(overview.impact(session)["via"]) == {rid, child}
    assert session.revision == rev


def test_incomplete_utf8_diagnostic_keeps_parse_failure(session, monkeypatch):
    import subprocess
    import sys

    from bioflow.services import validators

    rel = "1.数据质控/invalid.R"
    path = session.root / rel
    path.write_text("invalid")
    real_run = subprocess.run

    def truncated_diagnostic(args, **kwargs):
        assert args[1] == "--vanilla"
        return real_run(
            [sys.executable, "-I", "-c", "import os;os.write(2,b'bad '+bytes([230]));os._exit(1)"],
            **kwargs,
        )

    monkeypatch.setattr(validators.shutil, "which", lambda name: "Rscript")
    monkeypatch.setattr(validators.subprocess, "run", truncated_diagnostic)
    result = validators._check_script_syntax(session, rel, path, "r")
    assert result["status"] == "fail" and "bad" in str(result)
