"""Three-item journal fault injection. Only synthetic projects in tmp_path."""

import multiprocessing
import os
from contextlib import contextmanager

import pytest

from bioflow.runtime import Session
from bioflow.services import cleanup, plans, recovery
from tests.integration.test_rc2_scope import output

COMPLETIONS = {"artifact_archived", "artifact_restored", "recovery_registration_completed"}
CASES = [
    (stage, index) for stage in ("before", "after", "sql", "commit") for index in (1, 2, 3)
] + [("receipt", 3)]


def stop_worker(root, plan, stage, index):
    move = cleanup.move_no_replace
    count = 0

    def moving(a, b):
        nonlocal count
        count += 1
        if count == index and stage == "before":
            os._exit(77)
        move(a, b)
        if count == index and stage == "after":
            os._exit(77)

    cleanup.move_no_replace = moving
    with Session.open(project=root) as child:
        write, event = child.write, child.event

        def emit(tx, action, **kwargs):
            result = event(tx, action, **kwargs)
            if count == index and stage == "sql" and action in COMPLETIONS:
                os._exit(77)
            return result

        @contextmanager
        def transaction(*args, **kwargs):
            with write(*args, **kwargs) as tx:
                yield tx
            if count == index and stage == "commit":
                os._exit(77)

        child.write, child.event = transaction, emit
        plans.apply_plan(child, plan["id"], digest=plan["digest"])
        if count == index and stage == "receipt":
            os._exit(77)


def prepare(session, restore=False):
    runs = [output(session, name) for name in ("first", "middle", "last")]
    batch = cleanup.prepare_archive(session, run_ids=runs)
    if restore:
        p = batch["plan"]
        plans.apply_plan(session, p["id"], digest=p["digest"])
        batch = cleanup.prepare_restore(session, [i["artifact_id"] for i in batch["items"]])
    return batch


def interrupt(session, batch, stage, index):
    worker = multiprocessing.get_context("spawn").Process(
        target=stop_worker, args=(session.root, batch["plan"], stage, index)
    )
    worker.start()
    worker.join(30)
    if worker.is_alive():
        worker.terminate()
        worker.join()
    assert worker.exitcode == 77


@pytest.mark.parametrize("restore", [False, True], ids=["archive", "restore"])
@pytest.mark.parametrize("stage,index", CASES)
def test_journal_convergence(session, restore, stage, index, monkeypatch):
    batch = prepare(session, restore)
    pid = batch["plan"]["id"]
    interrupt(session, batch, stage, index)
    count = index - int(stage == "before")
    ops = session.repo.file_operations(pid)
    assert len(ops) == len({o["id"] for o in ops}) == 3
    monkeypatch.setattr(cleanup, "move_no_replace", lambda *_: pytest.fail("second move"))
    snapshot = None
    for attempt in range(2):
        with Session.open(project=session.root) as current:
            result = recovery.apply(current)
            if attempt:
                assert result["status"] == "noop"
                assert snapshot == current.repo.conn.serialize()
            snapshot = current.repo.conn.serialize()
            assert not current.db.integrity_check() and not current.db.foreign_key_violations()
            assert recovery.scan(current)["manual_count"] == 3 - count
            assert (current.repo.plan(pid)["status"] == "applied") == (count == 3)
            events = current.repo.events(limit=-1)
            for i, (item, op) in enumerate(zip(batch["items"], ops, strict=True)):
                present = restore == (i < count)
                original = current.root / item["relpath"]
                trash = current.root / item["archive_relpath"]
                assert original.exists() == present and trash.exists() != present
                path = original if present else trash
                assert path.stat().st_ino == item["fingerprint"]["inode"]
                assert path.read_text() == "result-" + item["relpath"]
                row = current.repo.artifact(item["artifact_id"])
                assert op["artifact_id"] == row["id"]
                assert op["expected_fingerprint"] == row["fingerprint"] == item["fingerprint"]
                assert row["storage_status"] == ("present" if present else "archived")
                actual = [
                    e["action"]
                    for e in events
                    if e["action"] in COMPLETIONS
                    and (
                        e["payload"].get("operation_id") == op["id"]
                        or (
                            e["action"] == "recovery_registration_completed"
                            and e["target_id"] == op["artifact_id"]
                        )
                    )
                ]
                expected = "artifact_restored" if restore else "artifact_archived"
                if stage in {"after", "sql"} and i == index - 1:
                    expected = "recovery_registration_completed"
                assert actual == ([expected] if i < count else [])
                assert all(
                    e["payload"].get("operation_id") == op["id"]
                    for e in events
                    if e["action"] == "recovery_registration_completed"
                    and e["target_id"] == op["artifact_id"]
                )


@pytest.mark.parametrize("damage", ["phase", "missing_intent", "wrong_location"])
def test_inconsistent_journal_stops(session, damage):
    batch = prepare(session)
    interrupt(session, batch, "commit", 1)
    pid = batch["plan"]["id"]
    one, _, last = session.repo.file_operations(pid)
    with session.write() as tx:
        if damage == "phase":
            session.repo.update_file_operation(one["id"], phase="pending")
        elif damage == "missing_intent":
            tx.conn.execute("DELETE FROM file_operations WHERE id=?", (last["id"],))
        else:
            session.repo.update_file_operation(last["id"], archive_relpath=one["archive_relpath"])
        session.event(tx, "synthetic_journal_fault")
    before = session.repo.conn.serialize()
    assert not recovery.scan(session)["safe_count"]
    assert recovery.apply(session)["status"] == "noop"
    assert before == session.repo.conn.serialize()
