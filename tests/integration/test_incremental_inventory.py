import os
import sys

import pytest

from bioflow.services import discovery, plans
from tests.conftest import write_file
from tests.e2e.test_discovery import sample, scan


def test_unrelated_change_does_not_rehash_clean_scripts(session, cli_env, monkeypatch):
    sample(session.root)
    p = scan(cli_env, "-m", "A", "-m", "B", "--with-runs", "--prepare")
    plans.apply_plan(session, p["id"], digest=p["digest"])
    reads = []
    original = discovery._source_bytes

    def read(path):
        reads.append(path)
        return original(path)

    monkeypatch.setattr(discovery, "_source_bytes", read)
    assert not discovery.changes(session)["changes"]
    assert len(reads) == 2
    write_file(session.root, "A/new.txt")
    assert discovery.changes(session)["counts"] == {"added": 1}
    assert len(reads) == 2
    path = session.root / "A/1.Script/a.py"
    old = path.stat()
    path.write_text(path.read_text().replace("marker", "change"))
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert discovery.changes(session)["counts"]["modified"] == 1
    assert len(reads) == 3


@pytest.mark.skipif(sys.platform != "linux", reason="inotify")
def test_watcher_reuses_clean_tree_and_handles_dirty_paths(session, qc_chain, monkeypatch):
    monkeypatch.setenv("BIOFLOW_WATCH", "1")
    paths = []
    scan_dir = os.scandir

    def count(p):
        paths.append(p)
        return scan_dir(p)

    monkeypatch.setattr(discovery.os, "scandir", count)
    first = discovery.changes(session)
    assert paths
    paths.clear()
    assert discovery.changes(session) == first and not paths
    path = session.root / "1.数据质控/4.Result/qc_v1.rds"
    path.write_text("overwrite")
    assert discovery.changes(session)["counts"]["modified"] == 1 and not paths
    new = path.with_name("new.txt")
    new.write_text("new")
    assert any(c["path"].endswith("new.txt") for c in discovery.changes(session)["changes"])
    assert not paths
    new.unlink()
    path.rename(new)
    watched = discovery.changes(session)
    monkeypatch.delenv("BIOFLOW_WATCH")
    assert discovery.changes(session) == watched


@pytest.mark.skipif(sys.platform != "linux", reason="inotify")
def test_watcher_rescans_boundaries_and_expires(session, qc_chain, monkeypatch):
    from bioflow.services import inventory_watch

    monkeypatch.setenv("BIOFLOW_WATCH", "1")
    root = session.root
    discovery.changes(session)
    write_file(root, "X/new/sub.txt")
    assert any(c["path"] == "X/new/sub.txt" for c in discovery.changes(session)["changes"])
    (root / "X/new/.bioflow").mkdir()
    assert all(c["path"] != "X/new/sub.txt" for c in discovery.changes(session)["changes"])
    write_file(root, "X/file")
    assert any(c["path"] == "X/file" for c in discovery.changes(session)["changes"])
    session.policy.directories.protected.append("X")
    assert not any(c["path"].startswith("X/") for c in discovery.changes(session)["changes"])
    monkeypatch.setattr(inventory_watch, "TTL", 0)
    monkeypatch.setattr(inventory_watch, "_open", lambda: -1)
    assert discovery.changes(session) == discovery.changes(session)


def test_delta_uses_separate_limit_and_bounded_page(session, monkeypatch):
    monkeypatch.setattr(discovery, "MAX_ENTRIES", 2)
    for i in range(20):
        write_file(session.root, f"X/file{i}.txt")
    first = discovery.page(session, ["X"], "changes", 0, 3)
    assert first["totals"] == {"changes": 20} and len(first["items"]) == 3
    first["items"][0].clear()
    assert discovery.page(session, ["X"], "changes", 0, 3)["items"][0]["path"]


@pytest.mark.skipif(sys.platform != "linux", reason="inotify")
def test_watch_recovers_when_nested_project_marker_removed(session, monkeypatch):
    monkeypatch.setenv("BIOFLOW_WATCH", "1")
    write_file(session.root, "Nested/data.txt")
    marker = session.root / "Nested/bioflow.yaml"
    marker.write_text("nested")
    assert not any(c["path"].startswith("Nested/") for c in discovery.changes(session)["changes"])
    marker.unlink()
    assert any(c["path"] == "Nested/data.txt" for c in discovery.changes(session)["changes"])


@pytest.mark.skipif(sys.platform != "linux", reason="inotify")
def test_watch_burst_and_scope_change(session, monkeypatch):
    from bioflow.services import inventory_watch

    monkeypatch.setenv("BIOFLOW_WATCH", "1")
    write_file(session.root, "X/one")
    write_file(session.root, "Y/two")
    assert discovery.changes(session, modules=["X"])["counts"] == {"added": 1}
    assert discovery.changes(session, modules=["Y"])["changes"][0]["path"] == "Y/two"
    monkeypatch.setattr(inventory_watch, "MAX_EVENTS", 1)
    write_file(session.root, "Y/two-more")
    write_file(session.root, "Y/three")
    assert discovery.changes(session, modules=["Y"])["counts"] == {"added": 3}
