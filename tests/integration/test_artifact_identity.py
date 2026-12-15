"""A synthetic replacement must be observable without hashing file contents."""

import os

import pytest

from bioflow.core.models import ArtifactSpec
from bioflow.services import artifacts
from tests.conftest import write_file


def replace_same_metadata(path):
    previous = path.stat()
    other = path.with_name("replacement")
    other.write_bytes(b"BBBB")
    os.utime(other, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    other.replace(path)
    current = path.stat()
    assert (current.st_size, current.st_mtime_ns) == (previous.st_size, previous.st_mtime_ns)
    assert current.st_ino != previous.st_ino


@pytest.mark.parametrize("replace", [False, True], ids=["control", "replacement"])
def test_same_path_registration(session, replace):
    spec = ArtifactSpec(relpath="1.数据质控/result.tsv", kind="output")
    path = write_file(session.root, spec.relpath, "AAAA")
    original = artifacts.register_artifact(session, spec)
    if replace:
        replace_same_metadata(path)
    current = artifacts.register_artifact(session, spec)
    listed = {item["id"]: item for item in artifacts.artifact_entries(session)}
    drift = listed[original["id"]]["drift"]
    exists, reason = artifacts.artifact_availability(session.root, original)
    reused = current["id"] == original["id"]
    print(f"{replace=} {reused=} {drift=} {reason=}")
    assert exists
    assert reason == ("fingerprint_changed" if replace else None)
    assert session.repo.artifact(original["id"])["fingerprint"] == original["fingerprint"]
    assert reused != replace
    assert drift == reason
    assert listed[current["id"]]["drift"] is None
    assert artifacts.register_artifact(session, spec)["id"] == current["id"]


def test_identity_strength_and_cross_device():
    from bioflow.core.fingerprints import compare_fingerprints

    current = {"size": 4, "mtime_ns": 7, "inode": 5, "device": 9}
    check = compare_fingerprints(current, current)
    assert check.matches and check.strength == "metadata"
    old = compare_fingerprints({"size": 4, "mtime_ns": 7}, current)
    assert old.matches and old.strength == "partial_metadata"
    assert not compare_fingerprints({}, current).matches
    assert not compare_fingerprints({"size": 4}, current).matches
    for key in current:
        check = compare_fingerprints(current, current | {key: 21})
        assert not check.matches and check.reason == key.removesuffix("_ns") + "_changed"
    conflict = compare_fingerprints(current | {"sha256": "aa"}, current | {"sha256": "bb"})
    assert not conflict.matches and conflict.reason == "sha256_changed"


def test_finish_detects_replacement_without_reading_input(session, monkeypatch):
    from pathlib import Path

    from bioflow.core.models import FinishSpec, RunSpec
    from bioflow.services import nodes
    from tests.conftest import make_node

    rel = "1.数据质控/reads.bam"
    path = write_file(session.root, rel, "AAAA")
    node = make_node(session, "1.数据质控", "identity")
    original = Path.open

    def guard(self, *args, **kwargs):
        assert self != path, "metadata only"
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    input_artifact = artifacts.register_artifact(session, ArtifactSpec(relpath=rel, kind="input"))
    started = nodes.register_run(
        session, node, RunSpec(inputs=[{"artifact_id": input_artifact["id"]}])
    )
    replace_same_metadata(path)
    result = nodes.finish_run(session, started["run"]["id"], FinishSpec(exit_code=0))
    assert result["run"]["validity"] == "unknown"
    assert any("指纹" in item for item in result["validity_reasons"])
    assert artifacts.artifact_entries(session)[0]["drift"] == "fingerprint_changed"


def test_legacy_and_missing_fingerprint(session):
    spec = ArtifactSpec(relpath="1.数据质控/old.tsv")
    write_file(session.root, spec.relpath, "AAAA")
    item = artifacts.register_artifact(session, spec)
    legacy = {key: item["fingerprint"][key] for key in ("size", "mtime_ns")}
    assert artifacts.artifact_availability(session.root, item | {"fingerprint": legacy}) == (
        True,
        None,
    )
    assert artifacts.artifact_availability(session.root, item | {"fingerprint": {}}) == (
        True,
        "no_fingerprint",
    )


def test_nonpresent_listing_never_hashes_a_replacement(session, monkeypatch):
    from bioflow.core import fingerprints

    path = write_file(session.root, "1.数据质控/reused.bam", "AAAA")
    spec = ArtifactSpec(relpath="1.数据质控/reused.bam")
    registered = artifacts.register_artifact(session, spec)
    archived = registered | {
        "storage_status": "archived",
        "fingerprint": fingerprints.file_fingerprint(path) | {"sha256": "0" * 64},
    }
    monkeypatch.setattr(type(session.repo), "artifacts", lambda self: [archived])

    def fail(path):
        raise AssertionError("non-present file was read")

    monkeypatch.setattr(fingerprints, "sha256_file", fail)
    assert artifacts.artifact_entries(session)[0]["drift"] is None
