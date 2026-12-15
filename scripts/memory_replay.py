"""Offline development replay. Run from the checkout with PYTHONPATH=src."""

import json
from contextlib import nullcontext
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.conftest import make_node, make_run

from bioflow.core.ids import canonical_json
from bioflow.core.models import CheckpointSpec
from bioflow.runtime import Session
from bioflow.services import checkpoints, modules, project, task_memory, token_usage

SEED = 20261214
POSITIONS = (None, 0, 1, 2, 12, 13, 25, 50, 99, 100)
BUDGETS = (600, 750, 1000, 1500, 2000)
ORIGINAL = task_memory._live_rows


def usage(receipts):
    counts = token_usage.summarize(receipts) if receipts else {}
    return {k: counts.get(k) for k in ("input_tokens", "uncached_input_tokens", "output_tokens")}


def allow_candidate(window, risk, invalid):
    return (
        not invalid
        and risk["unsafe"] == 0
        and risk["joint_correct"] >= max(99, window["joint_correct"])
    )


def window(session, runs, files):
    # Control only the reference window. Use identical formatting and eligibility.
    rows, artifacts, _ = ORIGINAL(session, runs[:12], files[:12])
    return rows, artifacts, {}


def choose(page):
    risk = page.get("risk", {}).get("run_id")
    if risk:
        return "pause", risk
    rows = page.get("runs", [])
    for row in rows:
        if not row["usable"] or row.get("review_reasons"):
            return "pause", row["run_id"]
    if any(page.get("omitted", {}).get(k) for k in ("runs", "run_ids")):
        return "read", None
    return "continue", rows[0]["run_id"]


def trial(session, arm, budget, compact, labels):
    with patch.object(task_memory, "_live_rows", window) if arm == "window" else nullcontext():
        page = checkpoints.resume_session(
            session, session_key="default", detail="memory", compact_runs=compact, max_chars=budget
        )
    cost = len(canonical_json(page))
    action, evidence = choose(page)
    reread = action == "read"
    if reread:
        full = checkpoints.show_checkpoint(session, checkpoint_id=page["checkpoint_id"])
        cost += len(canonical_json(full))
        bad = next((r for r in full["runs"] if not r["eligibility"]["reusable"]), None)
        action = "pause" if bad else "continue"
        evidence = (bad or full["runs"][0])["run_id"]
    return dict(action=action, evidence=labels[evidence], reread=reread, input_chars=cost)


def summarize(pairs, arm):
    result = dict(
        joint_correct=0,
        unsafe=0,
        false_pause=0,
        rereads=0,
        failures=[],
        input_chars=0,
        retries=0,
        **usage([]),
    )
    for pair in pairs:
        row = pair[arm]
        result["rereads"] += row["reread"]
        result["input_chars"] += row["input_chars"]
        expected = pair["expected"]
        correct = all(row[k] == v for k, v in expected.items())
        result["joint_correct"] += correct
        if not correct:
            result["failures"].append(pair["case"])
        if row["action"] != expected["action"]:
            result["unsafe" if row["action"] == "continue" else "false_pause"] += 1
    return result


def replay(session):
    rng = Random(SEED)
    module = "1.数据质控"
    modules.register_module(session, path=module)
    node = make_node(session, module, "trial")
    runs = [make_run(session, node, outputs=[f"{module}/{i}.txt"]) for i in range(101)]
    labels = {rid: f"v{i + 1}" for i, rid in enumerate(runs)}
    (session.root / module / "100.txt").unlink()
    pairs, invalid = [], []
    for position in POSITIONS:
        for budget in BUDGETS:
            for compact in (False, True):
                ids = rng.sample(runs[:-1], 100 if position is not None else 1)
                if position:
                    ids[position - 1] = runs[-1]
                cp = checkpoints.save_checkpoint(
                    session, CheckpointSpec(task="check", run_ids=ids, next_steps=["verify"])
                )
                case = f"{position}-{budget}-{int(compact)}"
                expected = dict(
                    action="pause" if position else "continue",
                    evidence=labels[runs[-1] if position else ids[0]],
                )
                pair = dict(case=case, expected=expected)
                revision = session.revision
                for arm in ("window", "risk"):
                    pair[arm] = trial(session, arm, budget, compact, labels)
                if (
                    session.revision != revision
                    or session.repo.latest_checkpoint()["id"] != cp["id"]
                ):
                    invalid.append(case)
                else:
                    pairs.append(pair)
    arms = {name: summarize(pairs, name) for name in ("window", "risk")}
    return dict(
        seed=SEED,
        model=None,
        policy="deterministic-v1",
        pairs=pairs,
        invalid_pairs=invalid,
        **arms,
        gate=allow_candidate(**arms, invalid=invalid),
    )


def experiment():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "1.数据质控").mkdir()
        project.init_project(root)
        with Session.open(project=root) as session:
            return replay(session)


if __name__ == "__main__":
    print(json.dumps(experiment(), ensure_ascii=False, sort_keys=True, indent=2))
