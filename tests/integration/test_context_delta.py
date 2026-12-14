import json
from copy import deepcopy

import pytest

from bioflow.core.errors import UsageError
from bioflow.core.ids import canonical_json
from bioflow.core.models import CheckpointSpec
from bioflow.mcp import tools
from bioflow.services import checkpoints, context
from bioflow.storage.repositories import Repository
from tests.conftest import make_node, make_run


def fetch(session, since="start", **options):
    options.setdefault("detail", "compact")
    result = tools.get_context(session.root, since=since, **options)
    assert result["ok"], result
    return result["data"]


def merge(snapshot, delta):
    assert delta["kind"] == "delta"
    view = deepcopy(snapshot)
    view.update(delta.get("set", {}))
    for field in delta.get("unset", []):
        del view[field]
    for name, changes in delta.get("rows", {}).items():
        key = "run_id" if name.endswith("runs") else "artifact_id"
        items = {r[key]: r for r in view[name]}
        for rid in changes.get("removed", []):
            del items[rid]
        for row in changes.get("upsert", []):
            items.setdefault(row[key], {}).update(row)
        for rid, fields in changes.get("clear", {}).items():
            for field in fields:
                del items[rid][field]
        view[name] = [items[rid] for rid in changes.get("order", items)]
    return view


@pytest.mark.parametrize("detail", ["compact", "summary", "index", "full"])
def test_delta_refresh_and_scope(session, qc_chain, detail):
    before = session.revision
    first = fetch(session, detail=detail)
    assert first["kind"] == "snapshot"
    token = first["token"]
    assert len(token) <= 48
    assert fetch(session, token, detail=detail) == {"kind": "unchanged", "token": token}
    assert session.revision == before
    for opts in [
        {"session_key": "B"},
        {"query": "other"},
        {"module_id": "unknown"},
        {"top_k": 3},
        {"max_chars": 9000},
        {"include_history": True},
        {"detail": "index" if detail != "index" else "full"},
        {"cursor": "invalid"},
    ]:
        result = tools.get_context(session.root, since=token, **{"detail": detail, **opts})
        assert not result["ok"] and result["error"]["code"] == "usage_error"
    assert not tools.get_context(session.root, since="invalid")["ok"]


def test_only_changed_fields_and_retry(session, qc_chain):
    rid = make_run(session, qc_chain["node_qc"], params={"secret": "private" * 250})
    base = fetch(session)
    with session.write() as tx:
        Repository(tx.conn).update_run(rid, review_status="accepted")
        session.event(tx, "synthetic")
    result = fetch(session, base["token"])
    assert result["rows"] == {
        "current_runs": {"upsert": [{"run_id": rid, "review_status": "accepted"}]}
    }
    assert "private" not in str(result)
    assert fetch(session, base["token"]) == result
    assert merge(base["context"], result) == fetch(session)["context"]
    assert fetch(session, result["token"])["kind"] == "unchanged"


def test_disk_only_loss_restore_and_changed_warnings(session, qc_chain):
    before = session.revision
    first = fetch(session)
    path = session.root / "1.数据质控/4.Result/qc_v1.rds"
    moved = path.with_suffix(".temp")
    path.rename(moved)
    lost = fetch(session, first["token"])
    current = merge(first["context"], lost)
    assert current == fetch(session)["context"]
    assert lost["rows"]["current_artifacts"]["removed"]
    assert (
        lost["rows"]["unavailable_artifacts"]["upsert"][0]["unavailable_reason"]
        == "missing_on_disk"
    )
    assert "warnings" in lost["set"]
    moved.rename(path)
    restored = fetch(session, lost["token"])
    assert merge(current, restored) == first["context"]
    assert restored["token"] == first["token"] and session.revision == before


def test_ranking_history_and_checkpoint(session, qc_chain):
    opts = {"include_history": True, "top_k": 3, "session_key": "A"}
    first = fetch(session, **opts)
    rid = first["context"]["current_runs"][1]["run_id"]
    with session.write() as tx:
        Repository(tx.conn).update_run(rid, validity="invalidated")
        session.event(tx, "synthetic")
    checkpoints.save_checkpoint(session, CheckpointSpec(task="other-private", session_key="B"))
    checkpoints.save_checkpoint(session, CheckpointSpec(task="continue", session_key="A"))
    diff = fetch(session, first["token"], **opts)
    assert "other-private" not in str(diff)
    assert diff["set"]["checkpoint"]["task"] == "continue"
    assert rid in diff["rows"]["current_runs"]["removed"]
    assert diff["rows"]["historic_runs"]["upsert"][0]["run_id"] == rid
    assert merge(first["context"], diff) == fetch(session, **opts)["context"]
    next_base = fetch(session, **opts)
    make_run(session, qc_chain["node_qc"])
    update = fetch(session, next_base["token"], **opts)
    assert "order" in update["rows"]["current_runs"]
    assert merge(next_base["context"], update) == fetch(session, **opts)["context"]


def test_budget_and_irrelevant_revision(session, qc_chain):
    first = fetch(session, detail="index", max_chars=1250)
    assert len(canonical_json(first)) <= 1250
    assert first["context"]["next_cursor"]
    base = fetch(session, detail="index", top_k=20)
    make_node(session, "1.数据质控", "Unrelated")
    assert fetch(session, base["token"], detail="index", top_k=20)["kind"] == "unchanged"
    second = fetch(session, first["token"], detail="index", max_chars=1250)
    assert len(canonical_json(second)) <= 1250 and "next_cursor" in second["set"]
    assert (
        merge(first["context"], second) == fetch(session, detail="index", max_chars=1250)["context"]
    )
    with pytest.raises(UsageError):
        context.get_context(session, since="start", max_chars=28)


def test_portable_snapshot_after_cache_eviction(session, cli_env, tmp_path, qc_chain, monkeypatch):
    from bioflow.services import context_delta

    cache = context_delta.Baselines(capacity=1)
    monkeypatch.setattr(context_delta, "baselines", cache)
    path = tmp_path / "baseline.json"
    base = cli_env("--json", "context", "--detail", "compact", "--since", "start")
    assert base.exit_code == 0
    path.write_text(base.stdout)
    token = json.loads(base.stdout)["data"]["token"]
    fetch(session, query="other")
    assert fetch(session, token)["kind"] == "unchanged"
    fetch(session, query="other")
    checkpoints.save_checkpoint(session, CheckpointSpec(task="resume"))
    assert fetch(session, token)["kind"] == "snapshot"
    args = ("--json", "context", "--detail", "compact", "--since-file", str(path))
    delta = json.loads(cli_env(*args).stdout)["data"]
    assert delta["kind"] == "delta" and delta["set"]["checkpoint"]["task"] == "resume"
    bad = json.loads(base.stdout)
    bad["data"]["context"]["current_runs"].clear()
    path.write_text(json.dumps(bad))
    assert cli_env(*args).exit_code
    assert cli_env(*args, "--since", token).exit_code


def test_cache_retains_only_fingerprints_and_enforces_size(session, qc_chain, monkeypatch):
    from bioflow.services import context_delta

    cache = context_delta.Baselines()
    monkeypatch.setattr(context_delta, "baselines", cache)
    checkpoints.save_checkpoint(
        session, CheckpointSpec(task="DO-NOT-CACHE", session_key="separate")
    )
    base = fetch(session)
    cached = cache.get(base["token"])
    assert cached and "DO-NOT-CACHE" not in str(cached)
    assert ".rds" not in str(cached) and "min_cells" not in str(cached)
    cache.put("huge", {"x": "x" * 40000})
    assert cache.get("huge") is None
    assert len(canonical_json(fetch(session, base["token"]))) < len(canonical_json(base)) // 10


def test_delta_compares_visible_page_after_review_and_file_change(session, qc_chain):
    options = dict(detail="summary", include_history=True, top_k=5)
    base = fetch(session, **options)
    path = session.root / "2.细胞聚类/4.Result/deg_v1.csv"
    path.write_text("changed")
    delta = fetch(session, base["token"], **options)
    assert (
        delta["rows"]["unavailable_artifacts"]["upsert"][0]["unavailable_reason"]
        == "fingerprint_changed"
    )
    assert merge(base["context"], delta) == fetch(session, **options)["context"]
    with session.write() as tx:
        Repository(tx.conn).update_run(qc_chain["deg"], review_status="rejected")
        session.event(tx, "synthetic")
    revised = fetch(session, delta["token"], **options)
    assert revised["rows"]["current_runs"]["removed"] == [qc_chain["deg"]]
    assert merge(merge(base["context"], delta), revised) == fetch(session, **options)["context"]


def test_portable_snapshot_rejects_links_and_other_projects(session, cli_env, tmp_path, qc_chain):
    from bioflow.runtime import Session
    from bioflow.services import project

    exported = cli_env("--json", "context", "--since", "start")
    path = tmp_path / "page.json"
    path.write_text(exported.stdout)
    link = tmp_path / "link.json"
    link.symlink_to(path)
    assert cli_env("--json", "context", "--since-file", str(link)).exit_code
    other = tmp_path / "other"
    project.init_project(other)
    with Session.open(project=other, read_only=True) as other_session:
        with pytest.raises(UsageError):
            context.get_context(other_session, since_file=path)
        with pytest.raises(UsageError):
            context.get_context(other_session, since=json.loads(exported.stdout)["data"]["token"])


def test_delta_handles_field_removal_and_snapshot_fallback():
    from bioflow.services.context_delta import Refresh

    row = {"run_id": "id", "params": {"test": 1}, "node": "A"}
    before = {"current_runs": [row], "checkpoint": {"id": "old"}, "other": "x" * 500}
    first = Refresh("scope", 2000, "start", None).reply(before)
    current = {"current_runs": [{"run_id": "id", "node": "B"}], "other": "x" * 500}
    diff = Refresh("scope", 2000, first["token"], None).reply(current)
    assert merge(before, diff) == current
    empty = {"current_runs": []}
    reset = Refresh("scope", 2000, diff["token"], None).reply(empty)
    assert reset["kind"] == "snapshot" and reset["context"] == empty
