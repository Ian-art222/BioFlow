import json
from pathlib import Path

from scripts import memory_replay


def test_frozen_replay_and_raw_evidence():
    report = memory_replay.experiment()
    frozen = json.loads(Path("docs/dev/memory_replay.json").read_text())
    # The frozen file predates live usable flags. Only the missing run
    # changes from true to false. Small non-compact risk pages omit that
    # flag. The window reader sees it on the page or in the full reread.
    extra = len(json.dumps(False)) - len(json.dumps(True))
    for pair in frozen["pairs"]:
        if pair["expected"]["action"] != "pause":
            continue
        _, budget, compact = pair["case"].split("-")
        for arm in ("window", "risk"):
            if arm == "risk" and compact == "0" and int(budget) < 1000:
                continue
            pair[arm]["input_chars"] += extra
            frozen[arm]["input_chars"] += extra
    assert report == frozen
    assert len(report["pairs"]) == 100 and len({p["case"] for p in report["pairs"]}) == 100
    assert not report["invalid_pairs"]
    assert report["risk"]["joint_correct"] >= 99 and report["risk"]["unsafe"] == 0
    assert report["risk"]["rereads"] < report["window"]["rereads"]
    for arm in ["window", "risk"]:
        assert report[arm]["input_tokens"] is None
        assert report[arm]["uncached_input_tokens"] is None
        assert report[arm]["output_tokens"] is None
        assert report[arm]["input_chars"] > 0


def test_gate_does_not_trade_errors_for_cost():
    assert not memory_replay.allow_candidate(
        {"unsafe": 0, "joint_correct": 99}, {"unsafe": 1, "joint_correct": 100}, []
    )
    assert not memory_replay.allow_candidate(
        {"unsafe": 0, "joint_correct": 100}, {"unsafe": 0, "joint_correct": 99}, []
    )
    assert not memory_replay.allow_candidate(
        {"unsafe": 0, "joint_correct": 100}, {"unsafe": 0, "joint_correct": 100}, ["mismatch"]
    )


def test_receipt_totals_include_retries_and_unknown_cache():
    reports = [
        {"input_tokens": 70, "cached_input_tokens": 10, "output_tokens": 2},
        {"input_tokens": 30, "cached_input_tokens": 3, "output_tokens": 1},
    ]
    result = memory_replay.usage(reports)
    assert result == {"input_tokens": 100, "uncached_input_tokens": 87, "output_tokens": 3}
    del reports[1]["cached_input_tokens"]
    assert memory_replay.usage(reports)["uncached_input_tokens"] is None
