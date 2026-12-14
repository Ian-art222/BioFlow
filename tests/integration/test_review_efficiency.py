import os
from collections import Counter

import pytest

from bioflow.core import health
from bioflow.mcp import tools
from bioflow.services import discovery, overview, plans, project
from bioflow.storage.repositories import Repository
from tests.conftest import write_file
from tests.e2e.test_discovery import sample, scan


def test_share_review_across_queries_and_disk_changes(session, qc_chain, monkeypatch):
    calls = Counter()

    def count(obj, key):
        fn = getattr(obj, key)

        def wrap(*args, **kwargs):
            calls[key] += 1
            return fn(*args, **kwargs)

        monkeypatch.setattr(obj, key, wrap)

    for name in ("inventory_baseline", "graph_nodes", "dependency_edges", "module_counts"):
        count(Repository, name)
    count(health.nx, "strongly_connected_components")
    root = session.root
    assert tools.get_project_health(root)["ok"]
    assert not calls["module_counts"]
    assert tools.get_dashboard(root)["ok"] and tools.get_dashboard(root)["ok"]
    assert tools.scan_project(root, section="changes")["ok"]
    assert tools.get_file_impact(root)["ok"]
    assert set(calls.values()) == {1} and len(calls) == 5
    before = session.revision
    write_file(root, "1.数据质控/4.Result/qc_v1.rds", "changed file")
    assert tools.get_project_health(root)["data"]["by_code"]["file_modified"] == 1
    assert tools.get_dashboard(root)["data"]["impact_counts"]["affected"] == 5
    assert session.revision == before and set(calls.values()) == {1}
    with session.write() as tx:
        Repository(tx.conn).update_run(qc_chain["qc"], validity="invalidated")
        session.event(tx, "synthetic")
    assert overview.health_report(session)["by_code"]["unusable_parent"] >= 1
    assert calls["strongly_connected_components"] == 2


def test_cached_reports_are_isolated_and_document_alerts_are_live(session, qc_chain, monkeypatch):
    original = overview.dashboard(session)
    view = overview.dashboard(session)
    view["edges"].clear()
    view["runs"][0].clear()
    view["health"]["issues"][0].clear()
    view["impact"]["files"][0]["references"].clear()
    view["modules"][0].clear()
    assert original == overview.dashboard(session)
    assert all("references" not in f for f in discovery.changes(session)["changes"])
    get_docs = project.document_state

    def changed(s):
        docs, alerts = get_docs(s)
        docs["progress"]["stale"] = True
        return docs, alerts

    monkeypatch.setattr(project, "document_state", changed)
    assert overview.health_report(session)["by_code"]["document_stale"] == 1
    assert overview.dashboard(session, summary=True)["health"]["by_code"]["document_stale"] == 1


def test_scan_cache_checks_files_policy_and_structure(session, cli_env, monkeypatch):
    sample(session.root)
    plan = scan(cli_env, "-m", "A", "-m", "B", "--with-runs", "--prepare")
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    reads = []
    source = discovery._source_bytes

    def read(p):
        reads.append(p)
        return source(p)

    monkeypatch.setattr(discovery, "_source_bytes", read)
    assert not discovery.changes(session)["changes"]
    first = len(reads)
    assert first > 0
    overview.health_report(session)
    assert len(reads) == first
    p = session.root / "A/1.Script/a.py"
    st = p.stat()
    p.write_text(p.read_text().replace("marker", "change"))
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert overview.dashboard(session)["health"]["by_code"]["file_modified"] == 1
    assert not discovery.changes(session, modules=["B"])["changes"]
    (p.parent / ".bioflow").mkdir()
    assert not discovery.changes(session)["changes"]
    write_file(session.root, "A/new.txt")
    assert discovery.changes(session)["counts"] == {"added": 1}
    session.policy.directories.protected.append("A")
    assert not discovery.changes(session)["changes"]


def test_review_bypasses_cache_in_transaction(session, qc_chain):
    first = overview.health_report(session)
    with pytest.raises(RuntimeError):
        with session.write() as tx:
            Repository(tx.conn).update_run(qc_chain["qc"], validity="invalidated")
            session.event(tx, "synthetic")
            assert "unusable_parent" in overview.health_report(session)["by_code"]
            raise RuntimeError
    assert overview.health_report(session) == first


def test_scope_and_page_changes_reuse_only_matching_trace(session, qc_chain, monkeypatch):
    calls = []
    original = Repository.impact_bindings

    def observe(repo, paths):
        calls.append(paths)
        return original(repo, paths)

    monkeypatch.setattr(Repository, "impact_bindings", observe)
    path = "1.数据质控/4.Result/qc_v1.rds"
    write_file(session.root, path, "changed")
    first = overview.dashboard(session)
    assert overview.impact_page(session, limit=1)["next_offset"] == 1
    assert overview.impact_page(session, limit=2, offset=1)["counts"] == first["impact_counts"]
    assert len(calls) == 1
    scoped = overview.impact(session, path=path)
    assert len(calls) == 2
    scoped["via"].clear()
    scoped["files"][0]["references"].clear()
    assert overview.impact(session, path=path)["via"]
    assert len(calls) == 2
    (session.root / path).unlink()
    assert overview.impact(session, path=path)["files"][0]["status"] == "missing"
    assert len(calls) == 3
