from collections import Counter

from bioflow.core.models import CheckpointSpec
from bioflow.services import checkpoints, context, discovery, nodes, overview, warm_cache
from bioflow.storage.repositories import Repository


def save(session, run_id):
    return checkpoints.save_checkpoint(
        session, CheckpointSpec(session_key="partial", task="continue", run_ids=[run_id])
    )


def test_checkpoint_retains_projections_and_rereads_focus(session, qc_chain, monkeypatch):
    counts = Counter()
    for key in (
        "graph_nodes",
        "module_counts",
        "inventory_baseline",
        "unlinked_inputs",
        "impact_bindings",
    ):

        def wrap(*args, fn=getattr(Repository, key), key=key, **kwargs):
            counts[key] += 1
            return fn(*args, **kwargs)

        monkeypatch.setattr(Repository, key, wrap)
    save(session, qc_chain["qc"])
    previous = overview.dashboard(session)
    assert (
        context.get_context(session, detail="task")["current_runs"][0]["run_id"] == qc_chain["qc"]
    )
    save(session, qc_chain["deg"])
    new = overview.dashboard(session)
    assert previous["project"]["revision"] + 1 == new["project"]["revision"] == session.revision
    assert previous["edit_snapshot"] != new["edit_snapshot"]
    assert previous["health"] == new["health"]
    assert (
        context.get_context(session, detail="task")["current_runs"][0]["run_id"] == qc_chain["deg"]
    )
    assert len(counts) == 5 and set(counts.values()) == {1}
    nodes.set_validation_status(session, qc_chain["qc"], "passed")
    live = overview.dashboard(session)
    assert (
        next(r for r in live["runs"] if r["run_id"] == qc_chain["qc"])["validation_status"]
        == "passed"
    )
    assert (
        counts["graph_nodes"] == 2
        and counts["inventory_baseline"] == counts["unlinked_inputs"] == 1
    )


def test_cross_process_projection_invalidation(session, qc_chain, cli_env):
    stored = set(warm_cache.warm(session)["stored"])
    save(session, qc_chain["qc"])
    assert warm_cache.stats(session)["current"]
    assert all(warm_cache.read(session, name) is not None for name in stored)
    nodes.set_validation_status(session, qc_chain["qc"], "passed")
    stats = warm_cache.stats(session)
    assert not stats["current"] and stats["stale_entries"] == ["graph"]
    assert warm_cache.read(session, "graph") is None
    assert all(warm_cache.read(session, name) is not None for name in stored - {"graph"})
    with session.write() as tx:
        session.event(tx, "artifact_registered")
        session.event(tx, "checkpoint_saved")
    assert set(warm_cache.stats(session)["stale_entries"]) == {"graph", "inventory", "issues"}
    assert warm_cache.read(session, "summary") is not None
    with session.write() as tx:
        session.event(tx, "future_operation")
    save(session, qc_chain["deg"])
    assert set(warm_cache.stats(session)["stale_entries"]) == stored


def test_fresh_files_and_rollback_after_checkpoint(session, qc_chain):
    warm_cache.warm(session)
    first = discovery.changes(session)
    save(session, qc_chain["qc"])
    (session.root / "1.数据质控/4.Result/qc_v1.rds").write_text("changed")
    assert discovery.changes(session) != first
    with session.write() as tx:
        assert warm_cache.read(session, "summary") is None
        session.event(tx, "run_finished")
        session.event(tx, "checkpoint_saved")
    assert warm_cache.read(session, "summary") is None


def test_completed_notes_reuse_rank_unless_task_hints_change(session, qc_chain, monkeypatch):
    calls = []
    rank = context._rank_page

    def observe(*args, **kwargs):
        calls.append(1)
        return rank(*args, **kwargs)

    monkeypatch.setattr(context, "_rank_page", observe)
    save(session, qc_chain["qc"])
    one = context.get_context(session, detail="auto")
    spec = CheckpointSpec(
        task="continue", session_key="partial", run_ids=[qc_chain["qc"]], completed_steps=["done"]
    )
    checkpoints.save_checkpoint(session, spec)
    two = context.get_context(session, detail="auto")
    assert len(calls) == 1 and one["checkpoint"]["id"] != two["checkpoint"]["id"]
    save(session, qc_chain["deg"])
    three = context.get_context(session, detail="auto")
    assert len(calls) == 2 and three["current_runs"][0]["run_id"] == qc_chain["deg"]
