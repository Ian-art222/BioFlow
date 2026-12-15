"""Live evidence across independent projections and mixed proof strengths."""

import os

import pytest

from bioflow.core import fingerprints
from bioflow.core.models import ArtifactSpec, CheckpointSpec
from bioflow.services import artifacts, checkpoints, eligibility, nodes, overview, recovery
from bioflow.services.workbench import ReadOnlyProject
from tests.conftest import make_node, make_run, write_file
from tests.integration.test_rc2_scope import output


def rewrite(path, mode):
    before = path.stat()
    if mode == "inode":
        path.rename(path.with_suffix(".before"))
    path.write_bytes(b"x" * before.st_size)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (path.stat().st_ino == before.st_ino) == (mode == "same")


@pytest.mark.parametrize("mode", ["same", "inode"])
def test_diamond_live_proof(session, mode):
    root = output(session)
    a, b = output(session, "b", [root]), output(session, "c", [root])
    leaf = output(session, "leaf", [a, b])
    other = output(session, "other")
    affected = {root, a, b, leaf}
    ids = affected | {other}
    artifact = session.repo.refs_of_run(leaf)[0]
    checkpoints.save_checkpoint(
        session, CheckpointSpec(task="inspect", artifact_ids=[artifact["id"]])
    )
    web = ReadOnlyProject(session.root)
    history = session.repo.runs()
    before = session.repo.conn.serialize()
    try:
        first = web.changes(None)
        assert not first["overview"]["needs_review"]
        rewrite(session.root / "1.数据质控/a.tsv", mode)
        second = web.changes(first["cursor"])
        assert first["revision"] == second["revision"]
        assert {r["run_id"] for r in second["overview"]["runs"] if not r["reusable"]} == affected
        assert set(overview.impact(session)["via"]) == affected
        checks = eligibility.assess_runs(session, ids)
        assert checks[other]["reusable"]
        for rid in affected - {root}:
            assert checks[rid]["review_sources"] == [root]
            assert not checks[rid]["reusable"]
        for detail in ("memory", "full"):
            row = checkpoints.resume_session(session, session_key="default", detail=detail)[
                "artifacts"
            ][0]
            assert row["available"] and not row["reusable"]
        listed = artifacts.artifact_entries(session, run_id=leaf)[0]
        assert listed["exists"] and listed["integrity_verified"] and not listed["reusable"]
        assert not artifacts.artifact_entries(session, run_id=leaf, valid_only=True)
        assert session.repo.runs() == history and session.repo.conn.serialize() == before
    finally:
        web.close()


@pytest.mark.parametrize("suffix", ["bam", "rds", "fastq.gz", "unknown"])
def test_metadata_is_not_safe_reuse(session, monkeypatch, suffix):
    rel = "1.数据质控/a." + suffix
    rid = make_run(session, make_node(session, "1.数据质控", "a"), outputs=[rel])
    aid = session.repo.refs_of_run(rid)[0]["id"]
    checkpoints.save_checkpoint(session, CheckpointSpec(task="inspect", artifact_ids=[aid]))
    monkeypatch.setattr(fingerprints, "sha256_file", lambda *_: pytest.fail("unexpected read"))
    check = nodes.inspect_run(session, rid)["eligibility"]
    assert not check["reusable"] and "digest_unverified" in check["reasons"]["reusable"]
    for detail in ("memory", "full"):
        row = checkpoints.resume_session(session, session_key="default", detail=detail)[
            "artifacts"
        ][0]
        assert not row["reusable"] and "digest_unverified" in row["review_reasons"]
    assert recovery.scan(session)["items"][0]["kind"] == "integrity_unverified"


def test_standalone_old_and_skipped_proof(session, monkeypatch):
    rel = "1.数据质控/raw.bam"
    write_file(session.root, rel)
    item = artifacts.register_artifact(session, ArtifactSpec(relpath=rel))
    with session.write() as tx:
        session.repo.update_artifact(
            item["id"], fingerprint=item["fingerprint"] | {"sha256": "a" * 64}
        )
        session.event(tx, "synthetic_digest")
    checkpoints.save_checkpoint(session, CheckpointSpec(task="inspect", artifact_ids=[item["id"]]))
    monkeypatch.setattr(fingerprints, "sha256_file", lambda *_: pytest.fail("unexpected read"))
    assert recovery.scan(session)["items"][0]["kind"] == "integrity_unverified"
    row = checkpoints.show_checkpoint(session)["artifacts"][0]
    assert row["exists"] and not row["reusable"] and not row["integrity_verified"]


def test_script_in_place(session):
    rel = "1.数据质控/check.R"
    path = write_file(session.root, rel)
    rid = make_run(
        session,
        make_node(session, "1.数据质控", "code"),
        script=rel,
        outputs=["1.数据质控/output.txt"],
    )
    assert nodes.inspect_run(session, rid)["eligibility"]["reusable"]
    rewrite(path, "same")
    assert (
        "script_version_unproven"
        in nodes.inspect_run(session, rid)["eligibility"]["reasons"]["reusable"]
    )


def test_unwatched_registered_file_rechecked(session, monkeypatch):
    from bioflow.services import inventory_watch

    monkeypatch.setattr(inventory_watch, "_open", lambda: -1)
    output(session)
    web = ReadOnlyProject(session.root)
    try:
        first = web.changes(None)
        rewrite(session.root / "1.数据质控/a.tsv", "same")
        web.observer.started -= inventory_watch.TTL + 1
        next_page = web.changes(first["cursor"])
        assert next_page["revision"] == first["revision"]
        assert next_page["overview"]["needs_review"] == 1
    finally:
        web.close()


def test_weak_upstream_blocks_acceptance(session, qc_chain):
    from bioflow.core.errors import ConflictError
    from bioflow.services import branches

    leaf = qc_chain["deg"]
    branches.create_branch(session, name="weak", tips=[leaf])
    with pytest.raises(ConflictError):
        branches.accept_branch(session, "weak")
    assert not artifacts.artifact_entries(session, run_id=leaf, valid_only=True)
    assert session.repo.run(leaf)["validity"] == "valid"


def test_old_binary_digest_never_enables_archive(session, monkeypatch):
    from bioflow.services import cleanup

    rel = "1.数据质控/old.bam"
    rid = make_run(session, make_node(session, "1.数据质控", "legacy"), outputs=[rel])
    row = session.repo.refs_of_run(rid)[0]
    with session.write() as tx:
        session.repo.update_artifact(
            row["id"], fingerprint=row["fingerprint"] | {"sha256": "0" * 64}
        )
        session.event(tx, "synthetic_digest")
    monkeypatch.setattr(fingerprints, "sha256_file", lambda *a, **kw: pytest.fail("binary read"))
    assert not cleanup.collect_archive_candidates(session, run_ids=[rid])["candidates"]


def test_changed_during_digest_not_verified(session, monkeypatch):
    rid = output(session)
    read = fingerprints.sha256_file

    def edit_after_read(path, *args, **kwargs):
        value = read(path, *args, **kwargs)
        rewrite(path, "same")
        return value

    monkeypatch.setattr(fingerprints, "sha256_file", edit_after_read)
    assert not nodes.inspect_run(session, rid)["eligibility"]["reusable"]


def test_missing_producer_is_not_run_evidence(session):
    rel = "1.数据质控/orphan.tsv"
    write_file(session.root, rel)
    item = artifacts.register_artifact(session, ArtifactSpec(relpath=rel))
    checkpoints.save_checkpoint(session, CheckpointSpec(task="inspect", artifact_ids=[item["id"]]))
    result = checkpoints.show_checkpoint(session)
    row = result["artifacts"][0]
    assert row["integrity_verified"] and not row["reusable"]
    assert "producer_unknown" in row["review_reasons"] and result["warnings"]


@pytest.mark.parametrize(
    "overrides", [{"validation_status": "unknown"}, {"review_status": "unknown"}, {"evidence": {}}]
)
def test_unknown_run_state_cannot_certify_reuse(overrides):
    from bioflow.core.state_rules import run_eligibility
    from tests.integration.test_run_eligibility import accepted

    check = run_eligibility(accepted(**overrides), scope="dependencies", has_output=True)
    assert not check["reusable"] and not check["formal_evidence"]


def test_summary_propagates_risk_without_expanding_source_lists(session):
    root = output(session)
    middle = output(session, "next", [root])
    leaf = output(session, "last", [middle])
    other = output(session, "independent")
    ids = {root, middle, leaf, other}
    with session.write() as tx:
        for rid in (root, middle):
            session.repo.update_run(rid, evidence={})
        session.event(tx, "synthetic_missing_exit")
    details = eligibility.assess_runs(session, ids)
    compact = eligibility.assess_runs(session, ids, include_sources=False)
    assert details[leaf]["review_sources"] == sorted([root, middle])
    assert not details[leaf]["reusable"] and details[other]["reusable"]
    for rid in ids:
        assert compact[rid] == {k: v for k, v in details[rid].items() if k != "review_sources"}
