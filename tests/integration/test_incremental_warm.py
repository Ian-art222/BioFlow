import json

import pytest

from bioflow.core.errors import ConflictError
from bioflow.services import artifacts, discovery, nodes, overview, warm_cache
from bioflow.storage.repositories import Repository
from tests.integration.test_task_memory import save


def test_incremental_graph_and_read_only_patch(session, qc_chain, monkeypatch):
    warm_cache.warm(session)
    save(session)
    before = session.db.connection.total_changes
    same = warm_cache.warm(session, incremental=True)
    assert not same["stored"] and len(same["reused"]) == 5
    assert session.db.connection.total_changes == before
    nodes.set_validation_status(session, qc_chain["qc"], "passed")
    revision = session.revision
    old = Repository.graph_nodes

    def small(repo, *, ids=None, **kwargs):
        assert ids == {qc_chain["qc"]}
        return old(repo, ids=ids, **kwargs)

    monkeypatch.setattr(Repository, "graph_nodes", small)
    for attr in ("dependency_edges", "inventory_baseline", "context_candidates"):
        monkeypatch.setattr(
            Repository, attr, lambda *a, **kw: pytest.fail("unexpected full rebuild")
        )
    rows = overview.dashboard(session)["runs"]
    assert next(r for r in rows if r["run_id"] == qc_chain["qc"])["validation_status"] == "passed"
    assert warm_cache.stats(session)["stale_entries"] == ["graph"]
    receipt = warm_cache.warm(session, incremental=True)
    assert receipt["patched"] == {"graph": 1}
    assert receipt["stored"] == ["graph"] and len(receipt["reused"]) == 4
    assert warm_cache.stats(session)["current"] and session.revision == revision
    assert warm_cache.read(session, "graph")[0] == rows


def test_inventory_patch_uses_latest_registration(session, qc_chain, monkeypatch, cli_env):
    warm_cache.warm(session)
    aid = next(
        a["id"] for a in session.repo.refs_of_run(qc_chain["deg"]) if a["ref_role"] == "output"
    )
    (session.root / "2.细胞聚类/4.Result/deg_v1.csv").unlink()
    artifacts.refresh_artifact_status(session, aid)
    expected = session.repo.inventory_baseline()
    monkeypatch.setattr(Repository, "inventory_baseline", lambda *a: pytest.fail("full baseline"))
    assert discovery.changes(session)["counts"]["missing"] >= 1
    result = json.loads(cli_env("--json", "index", "warm", "--incremental").stdout)["data"]
    assert result["patched"] == {"inventory": 1} and result["stored"] == ["inventory"]
    assert warm_cache.read(session, "inventory") == expected
    assert cli_env("index", "warm", "--clear", "--incremental").exit_code != 0


def test_unknown_change_forces_rebuild_and_race_rejected(session, qc_chain, monkeypatch):
    warm_cache.warm(session)
    with session.write() as tx:
        session.event(tx, "unknown")
    assert len(warm_cache.warm(session, incremental=True)["rebuilt"]) == 5
    nodes.set_validation_status(session, qc_chain["qc"], "passed")
    original = Repository.graph_nodes

    def race(repo, **opts):
        save(session)
        return original(repo, **opts)

    monkeypatch.setattr(Repository, "graph_nodes", race)
    with pytest.raises(ConflictError):
        warm_cache.warm(session, incremental=True)
    assert not warm_cache.stats(session)["current"]


def test_incremental_repairs_single_corrupt_entry(session, qc_chain):
    warm_cache.warm(session)
    with session.write(bump_revision=False) as tx:
        tx.conn.execute("UPDATE context_index_meta SET value='bad' WHERE key GLOB 'warm:*:graph:*'")
        session.event(tx, "external_job_observed")
    result = warm_cache.warm(session, incremental=True)
    assert result["rebuilt"] == ["graph"] and len(result["reused"]) == 4
    assert warm_cache.read(session, "graph") and warm_cache.stats(session)["current"]


def test_patch_repeated_artifact_registration_uses_latest_fingerprint(session, qc_chain):
    from bioflow.core.models import ArtifactSpec

    warm_cache.warm(session)
    path = "2.细胞聚类/4.Result/deg_v1.csv"
    for data in ("new", "new again"):
        (session.root / path).write_text(data)
        artifacts.register_artifact(session, ArtifactSpec(relpath=path, kind="output"))
    expected = session.repo.inventory_baseline()
    result = warm_cache.warm(session, incremental=True)
    assert result["patched"] == {"inventory": 2} and result["rebuilt"] == ["issues"]
    assert warm_cache.read(session, "inventory") == expected
    assert not any(c["path"] == path for c in discovery.changes(session)["changes"])
