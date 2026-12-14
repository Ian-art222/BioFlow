"""Inject storage faults into one disposable Linux project. No real mount changes."""

import argparse
import errno
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bioflow.core.errors import SafetyError, StorageError
from bioflow.core.models import CheckpointSpec
from bioflow.runtime import Session
from bioflow.services import checkpoints, project, token_usage


@contextmanager
def expect(error, *, outcome=None, code=None):
    try:
        yield
    except error as exc:
        if outcome is not None and exc.details.get("outcome") != outcome:
            raise ValueError("wrong commit outcome") from exc
        if code is not None and exc.details.get("errno") != code:
            raise ValueError("unexpected storage error") from exc
    else:
        raise RuntimeError("fault did not stop the caller")


@contextmanager
def connection_fault(root, phase):
    # Use a real SQLite transaction. Lose either the final update or the
    # acknowledgement AFTER the real commit, not just the return value of a mock.
    class Connection(sqlite3.Connection):
        def execute(self, sql, *args):
            if phase == "before_commit" and sql.startswith("UPDATE project_meta SET revision"):
                raise sqlite3.OperationalError("simulated write interruption")
            result = super().execute(sql, *args)
            if phase == "lost_ack" and sql == "COMMIT":
                raise sqlite3.OperationalError("simulated lost acknowledgement")
            return result

    original = sqlite3.connect
    with patch(
        "sqlite3.connect", side_effect=lambda *a, **kw: original(*a, factory=Connection, **kw)
    ):
        with Session.open(project=root) as s:
            yield s


def simulate(root):
    project.init_project(root, name="synthetic")
    spec = CheckpointSpec(session_key="fault", task="reconnect", next_steps=["verify"])
    with Session.open(project=root) as s:
        rev = s.revision
        lock = s.db.lock.path
        with (
            patch("fcntl.flock", side_effect=OSError(errno.ENOLCK, "unavailable")),
            expect(SafetyError, code=errno.ENOLCK),
        ):
            checkpoints.save_checkpoint(s, spec)
        with expect(SafetyError), s.write() as tx:
            checkpoints.save_checkpoint_in_tx(s, tx, spec)
            lock.rename(root / "retired.lock")
            lock.touch(exist_ok=False)
        # Only the pre-commit lookup is stale, acquisition still succeeds.
        original_lstat = Path.lstat

        def stale_on_commit(path):
            if path == lock and s.db.connection.in_transaction:
                raise OSError(errno.ESTALE, "stale")
            return original_lstat(path)

        with patch.object(Path, "lstat", stale_on_commit), expect(StorageError, code=errno.ESTALE):
            checkpoints.save_checkpoint(s, spec)
    with (
        connection_fault(root, "before_commit") as s,
        expect(StorageError, outcome="not_committed"),
    ):
        checkpoints.save_checkpoint(s, spec)
    receipt = dict(id="fixture-id", model="fixture", usage=dict(input_tokens=11, output_tokens=2))
    with connection_fault(root, "lost_ack") as s, expect(StorageError, outcome="unknown"):
        token_usage.record(s, "fault", receipt)
    with Session.open(project=root) as writer, Session.open(project=root, read_only=True) as reader:
        if reader.revision != rev or reader.repo.latest_checkpoint("fault") is not None:
            raise RuntimeError("uncommitted checkpoint visible")
        if token_usage.record(writer, "fault", receipt)["recorded"]:
            raise RuntimeError("replay duplicated a committed receipt")
        with writer.write() as tx:
            saved = checkpoints.save_checkpoint_in_tx(writer, tx, spec)
            if reader.repo.latest_checkpoint("fault") is not None:
                raise RuntimeError("dirty read")
        if (
            checkpoints.resume_session(reader, session_key="fault", detail="memory")[
                "checkpoint_id"
            ]
            != saved["id"]
        ):
            raise RuntimeError("reader missed committed checkpoint")
    with Session.open(project=root, read_only=True) as s:
        counts = dict(s.db.connection.execute("SELECT action,count(*) FROM events GROUP BY action"))
        if (
            counts.get("usage_received") != 1
            or counts.get("checkpoint_saved") != 1
            or s.revision != rev + 1
            or token_usage.report(s, session_key="fault")["total_tokens"] != 13
            or s.db.integrity_check()
            or s.db.foreign_key_violations()
        ):
            raise RuntimeError("reconnect integrity failed")
    return dict(
        simulation=True,
        lock_service_lost="blocked",
        lock_replaced="blocked",
        stale_handle="blocked",
        before_commit="not_committed",
        lost_ack="unknown",
        duplicate_commits=0,
        dirty_reads=0,
        read_after_reconnect=True,
        integrity="ok",
    )


def verify(parent):
    with TemporaryDirectory(dir=parent, prefix="bioflow-faults-") as folder:
        report = simulate(Path(folder))
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, required=True)
    verify(parser.parse_args().parent)
