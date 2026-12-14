"""Multiprocess or MPI storage test in a new temporary synthetic project."""

import argparse
import hashlib
import json
import multiprocessing
import os
import resource
import socket
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from bioflow.core.errors import ConflictError
from bioflow.core.models import CheckpointSpec
from bioflow.runtime import Session
from bioflow.services import checkpoints, discovery, project


def interrupted_writer(root):
    # Only ever run in a newly created disposable project in a child process.
    with Session.open(project=root) as session, session.write() as tx:
        tx.event(action="interrupted_probe", actor="test", interface="cli")
        os._exit(37)


def check_recovery(root, revision):
    child = multiprocessing.get_context("spawn").Process(target=interrupted_writer, args=(root,))
    child.start()
    child.join(timeout=90)
    if child.is_alive():
        child.terminate()
        child.join()
        raise TimeoutError("interrupted writer stalled")
    if child.exitcode != 37:
        raise RuntimeError("probe never reached uncommitted transaction")
    with Session.open(project=root) as session:
        if (
            session.revision != revision
            or session.db.connection.execute(
                "SELECT 1 FROM events WHERE action='interrupted_probe'"
            ).fetchone()
        ):
            raise ValueError("interrupted commit visible")


def worker(root, number, rounds, cpu):
    if cpu is not None:
        os.sched_setaffinity(0, {cpu})
        if os.sched_getaffinity(0) != {cpu}:
            raise RuntimeError("affinity mismatch")
    retries = 0
    with Session.open(project=root) as session:
        for i in range(rounds):
            key = f"worker-{number}"
            saved = checkpoints.save_checkpoint(
                session, CheckpointSpec(session_key=key, task="probe", completed_steps=[str(i)])
            )
            for attempt in range(10):
                try:
                    memory = checkpoints.resume_session(session, session_key=key, detail="memory")
                    break
                except ConflictError:
                    if attempt == 9:
                        raise
                    retries += 1
                    time.sleep(0.01)

            if memory["checkpoint_id"] != saved["id"]:
                raise ValueError("lost checkpoint")
    return rounds, retries


def verify_ranks(rows, workers, rounds, min_hosts):
    hosts = {r["host"] for r in rows}
    if (
        len(rows) != workers
        or {r["rank"] for r in rows} != set(range(workers))
        or any(r["commits"] != rounds for r in rows)
    ):
        raise ValueError("missing or inconsistent rank reports")
    if len(hosts) < min_hosts:
        raise ValueError("insufficient distinct hostnames for this test")
    return [(r["commits"], r["retries"]) for r in rows], len(hosts)


def mpi_worker(root, project_id, workers, rounds):
    rank = int(os.environ.get("OMPI_COMM_WORLD_RANK", os.environ.get("PMI_RANK", "-1")))
    if not 0 <= rank < workers or not root.name.startswith("bioflow-scale-"):
        raise ValueError("invalid MPI probe")
    with Session.open(project=root, read_only=True) as session:
        if session.project_id != project_id:
            raise ValueError("MPI ranks see different projects")
    # Ensure the peers see the same scratch tree before writing checkpoints.
    (root / f"ready-{rank}").touch(exist_ok=False)
    deadline = time.monotonic() + 90
    while any(not (root / f"ready-{i}").is_file() for i in range(workers)):
        if time.monotonic() > deadline:
            raise TimeoutError("MPI barrier: check scratch visibility")
        time.sleep(0.1)
    commits, retries = worker(root, rank, rounds, None)
    host = hashlib.sha256(socket.gethostname().encode()).hexdigest()
    with (root / f"rank-{rank}.json").open("x") as f:
        json.dump(dict(rank=rank, host=host, commits=commits, retries=retries), f)


def mpi_test(root, project_id, workers, rounds, mpi, min_hosts):
    placement = ["--host", f"localhost:{workers}", "--bind-to", "none"] if mpi == "local" else []
    subprocess.run(
        [
            "mpirun",
            *placement,
            "-np",
            str(workers),
            sys.executable,
            str(Path(__file__).resolve()),
            "--rank",
            str(root.resolve()),
            project_id,
            str(workers),
            str(rounds),
        ],
        check=True,
    )
    reports = [json.loads((root / f"rank-{i}.json").read_text()) for i in range(workers)]
    return verify_ranks(reports, workers, rounds, min_hosts)


def verify(
    parent,
    files,
    workers,
    rounds,
    crash_test=False,
    cpus=None,
    mpi=None,
    min_hosts=1,
    lock_timeout=5,
):
    if not 1 <= min_hosts <= workers or (min_hosts > 1 and mpi != "allocation") or (mpi and cpus):
        raise ValueError("check MPI placement and host count")
    if cpus is not None and (not cpus or not set(cpus) <= os.sched_getaffinity(0)):
        raise ValueError("specify allowed CPU IDs")
    with TemporaryDirectory(prefix="bioflow-scale-", dir=parent) as temp:
        root = Path(temp)
        project.init_project(root, name="synthetic")
        config = root / "bioflow.yaml"
        policy = yaml.safe_load(config.read_text(encoding="utf-8"))
        policy["project"]["write_lock_timeout_s"] = lock_timeout
        config.write_text(yaml.safe_dump(policy, allow_unicode=True), encoding="utf-8")
        start = time.monotonic()
        for base in range(0, files, 1000):
            folder = root / "old" / f"batch-{base}"
            folder.mkdir(parents=True)
            for n in range(min(1000, files - base)):
                (folder / f"{n}.txt").touch(exist_ok=False)
        made = time.monotonic()
        with Session.open(project=root) as session:
            result = discovery.census(session, modules=["old"])
            if result["files"] != files:
                raise ValueError(result)
            scanned = time.monotonic()
            project_id = session.project_id
            rev = session.revision
            mode = session.db.connection.execute("PRAGMA journal_mode").fetchone()[0]
        print(
            json.dumps(
                {
                    "files": files,
                    "create_s": made - start,
                    "census_s": scanned - made,
                    "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                }
            ),
            flush=True,
        )
        if crash_test:
            check_recovery(root, rev)
        started = time.monotonic()
        if mpi:
            totals, hosts = mpi_test(root, project_id, workers, rounds, mpi, min_hosts)
        else:
            hosts = 1
            with ProcessPoolExecutor(
                workers, mp_context=multiprocessing.get_context("spawn")
            ) as pool:
                futures = [
                    pool.submit(worker, root, i, rounds, cpus[i % len(cpus)] if cpus else None)
                    for i in range(workers)
                ]
                totals = [f.result() for f in futures]
        completed = sum(n for n, _ in totals)
        retries = sum(n for _, n in totals)
        with Session.open(project=root, read_only=True) as session:
            counts = session.db.connection.execute(
                "SELECT count(*),count(distinct revision) FROM events WHERE action='checkpoint_saved'"
            ).fetchone()
            if (
                session.revision - rev != completed
                or tuple(counts) != (completed, completed)
                or session.db.integrity_check()
                or session.db.foreign_key_violations()
            ):
                raise ValueError("inconsistent commits")
            print(
                json.dumps(
                    {
                        "workers": workers,
                        "distinct_hostnames": hosts,
                        "mpi": mpi,
                        "lock_timeout_s": lock_timeout,
                        "commits": completed,
                        "read_retries": retries,
                        "journal": mode,
                        "concurrent_s": time.monotonic() - started,
                        "interrupted_write": "rolled_back" if crash_test else "untested",
                        "cpus": sorted(set(cpus[:workers])) if cpus else None,
                        "integrity": "ok",
                    }
                ),
                flush=True,
            )


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "--rank":
        mpi_worker(Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5]))
        sys.exit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--files", type=int, default=10000)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=25)
    parser.add_argument(
        "--crash-test",
        action="store_true",
        help="Exit a child inside a synthetic transaction before concurrent writes",
    )
    parser.add_argument(
        "--cpus", type=int, nargs="+", help="Pin workers round-robin to these Linux CPU IDs"
    )
    parser.add_argument(
        "--mpi",
        choices=["local", "allocation"],
        help="Open MPI localhost or explicitly allocated nodes",
    )
    parser.add_argument(
        "--min-hosts", type=int, default=1, help="Require this many different hostnames"
    )
    parser.add_argument(
        "--lock-timeout",
        type=int,
        default=5,
        help="Project lock acquisition timeout in seconds (1-300)",
    )
    args = parser.parse_args()
    if min(args.files, args.workers, args.rounds) < 1:
        parser.error("positive counts required")
    verify(**vars(args))
