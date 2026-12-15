"""Isolated synthetic regressions for both directions of the file journal."""
import multiprocessing
import os

import pytest

from bioflow.runtime import Session
from bioflow.services import cleanup, plans, recovery
from tests.conftest import make_node, make_run


def output(s, name="a", parents=None):
    module = "2.细胞聚类" if parents else "1.数据质控"
    return make_run(s, make_node(s, module, name), inputs=parents, outputs=[f"{module}/{name}.tsv"])


def apply(s, p):
    return plans.apply_plan(s, p["id"], digest=p["digest"])


def test_same_metadata(session):
    p = cleanup.prepare_archive(session, run_ids=[output(session)])
    apply(session, p["plan"])
    item = p["items"][0]
    plan = cleanup.prepare_restore(session, [item["artifact_id"]])["plan"]
    path = session.root / item["archive_relpath"]
    st = path.stat()
    path.write_bytes(b"B" * st.st_size)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert apply(session, plan)["failed"]
    assert path.exists()


def test_noop(session):
    before = session.revision
    assert recovery.apply(session)["status"] == "noop"
    assert session.revision == before


def interrupt(root, plan, stage):
    move = cleanup.move_no_replace
    def stop(src, dst):
        if stage == "before":
            os._exit(77)
        move(src, dst)
        if stage == "after":
            os._exit(77)
    cleanup.move_no_replace = stop
    with Session.open(project=root) as s:
        original = s.event
        def event(tx, name, **kwargs):
            if name in {"archive_finished", "restore_finished"} and stage == "registered":
                os._exit(77)
            return original(tx, name, **kwargs)
        s.event = event
        apply(s, plan)
        os._exit(77)


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("stage", ["before", "after", "registered", "receipt"])
def test_restart(session, restore, stage):
    p = cleanup.prepare_archive(session, run_ids=[output(session)])
    item, plan = p["items"][0], p["plan"]
    aid = item["artifact_id"]
    if restore:
        apply(session, plan)
        plan = cleanup.prepare_restore(session, [aid])["plan"]
    child = multiprocessing.get_context("spawn").Process(target=interrupt, args=(session.root, plan, stage))
    child.start()
    child.join(20)
    assert child.exitcode == 77
    with Session.open(project=session.root) as s:
        assert len(s.repo.file_operations(plan["id"])) == 1
        recovery.apply(s)
        rev = s.revision
        assert recovery.apply(s)["status"] == "noop"
        assert s.revision == rev
        if stage == "before":
            assert recovery.scan(s)["manual_count"] == 1
        else:
            assert s.repo.plan(plan["id"])["status"] == "applied"
        present = restore != (stage == "before")
        assert (s.root / item["relpath"]).exists() == present
        assert (s.root / item["archive_relpath"]).exists() != present
        assert s.repo.artifact(aid)["storage_status"] == ("present" if present else "archived")


def test_old_metadata_is_not_proof(session):
    rid = make_run(session, make_node(session, "1.数据质控", "binary"),
                   outputs=["1.数据质控/binary.rds"])
    result = cleanup.collect_archive_candidates(session, run_ids=[rid])
    assert not result["candidates"]
    assert "sha256" not in result["blocked"][0]["fingerprint"]


def test_repair_scope_frozen(session):
    from bioflow.core.errors import ConflictError

    output(session)
    path = session.root / "1.数据质控/a.tsv"
    path.rename(path.with_suffix(".old"))
    plan = recovery.prepare(session)["plan"]
    path.write_text("changed")
    with pytest.raises(ConflictError):
        apply(session, plan)


def test_long_session_rechecks_disk_policy(session):
    plan = cleanup.prepare_archive(session, run_ids=[output(session)])["plan"]
    path = session.root / "bioflow.yaml"
    path.write_text(path.read_text().replace("archive_enabled: true", "archive_enabled: false"))
    result = apply(session, plan)
    assert result["failed"] and not result["moved"]
    assert (session.root / "1.数据质控/a.tsv").exists()


def test_repeated_cli_range(session, cli_env):
    import json

    a, b = output(session), output(session, "b")
    args = ["--json", "artifact", "archive", "--run", a, "--run", b, "--run", a]
    result = cli_env(*args, "--dry-run")
    assert json.loads(result.stdout)["data"]["target_runs"] == sorted([a,b])
    before = session.revision
    assert cli_env(*args, "--branch", "unknown", "--prepare").exit_code != 0
    assert session.revision == before
