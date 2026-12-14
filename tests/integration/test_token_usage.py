import json

import pytest

from bioflow.mcp import tools
from tests.integration.test_task_memory import save

A = {
    "id": "one",
    "model": "A",
    "usage": {
        "input_tokens": 100,
        "input_tokens_details": {"cached_tokens": 64},
        "output_tokens": 12,
        "output_tokens_details": {"reasoning_tokens": 8},
        "total_tokens": 112,
    },
}
B = {
    "id": "two",
    "model": "B",
    "usage": {"prompt_tokens": 15, "completion_tokens": 10, "total_tokens": 25},
}


def test_usage_jsonl_no_double_count(cli_env, tmp_path):
    path = tmp_path / "calls.jsonl"
    path.write_text(
        "\n".join(map(json.dumps, [A, A, {"type": "response.completed", "response": B}]))
    )
    result = cli_env("--json", "tokens", "--file", str(path))
    assert result.exit_code == 0, result.stdout
    data = json.loads(result.stdout)["data"]
    assert data["requests"] == 2 and data["duplicates"] == 1
    assert (
        data["total_tokens"] == 137 and data["input_tokens"] == 115 and data["output_tokens"] == 22
    )
    assert data["cached_input_tokens"] == 64 and data["reasoning_tokens"] == 8
    assert data["by_model"]["B"]["total_tokens"] == 25
    assert data["cached_reports"] == 1
    assert "one" not in str(data)


@pytest.mark.parametrize(
    "usage",
    [
        {},
        {"input_tokens": 1, "output_tokens": True},
        {"input_tokens": 2, "output_tokens": -1},
        {"input_tokens": 1, "output_tokens": 2, "total_tokens": 8},
        {"input_tokens": 1, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 3}},
    ],
)
def test_usage_rejects_bad_counts(cli_env, tmp_path, usage):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"usage": usage, "text": "unrelated"}))
    result = cli_env("--json", "tokens", "--file", str(path))
    assert result.exit_code != 0 and "unrelated" not in result.stdout


def test_checkpoint_usage_is_scoped(session, cli_env):
    save(session, evidence={"token_usage": A})
    save(session, evidence={"token_usage": A})
    save(session, session_key="other", evidence={"token_usage": B})
    save(session)
    report = tools.resume_session(session.root, "daily", detail="usage")
    assert report["ok"] and report["data"]["total_tokens"] == 112
    cli = cli_env("--json", "tokens", "--session-key", "daily")
    assert json.loads(cli.stdout)["data"] == report["data"]
    assert not tools.resume_session(session.root, "empty", detail="usage")["ok"]


def test_cumulative_samples_only_count_last(cli_env, tmp_path):
    path = tmp_path / "counts.jsonl"

    def sample(n):
        return {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": n,
                        "output_tokens": 10,
                        "total_tokens": n + 10,
                        "cached_input_tokens": 8,
                        "reasoning_output_tokens": 5,
                    }
                },
            },
        }

    path.write_text("\n".join(map(json.dumps, [sample(20), sample(40), sample(40)])))
    result = json.loads(cli_env("--json", "tokens", "--file", str(path)).stdout)["data"]
    assert result["total_tokens"] == 50 and result["cached_input_tokens"] == 8
    assert result["requests"] is None and result["samples"] == 3


def test_receipt_conflict_and_cumulative_reset(cli_env, tmp_path):
    path = tmp_path / "mixed.json"
    for values in (
        [A, {**B, "id": A["id"]}],
        [
            {
                "type": "event_msg",
                "payload": {"type": "token_count", "info": {"total_token_usage": item["usage"]}},
            }
            for item in (A, B)
        ],
    ):
        path.write_text(json.dumps(values))
        assert cli_env("--json", "tokens", "--file", str(path)).exit_code
    path.write_text(json.dumps(A))
    alias = tmp_path / "alias.json"
    alias.symlink_to(path)
    assert cli_env("--json", "tokens", "--file", str(alias)).exit_code
    assert cli_env("--json", "tokens", "--file", str(path), "--session-key", "daily").exit_code


def test_cached_counts_are_subsets_only_with_complete_coverage(cli_env, tmp_path):
    path = tmp_path / "one.json"
    path.write_text(json.dumps(A))
    result = json.loads(cli_env("--json", "tokens", "--file", str(path)).stdout)["data"]
    assert result["uncached_input_tokens"] == 36
    path.write_text(json.dumps([A, B]))
    mixed = json.loads(cli_env("--json", "tokens", "--file", str(path)).stdout)["data"]
    assert "uncached_input_tokens" not in mixed
    assert mixed["by_model"]["A"]["uncached_input_tokens"] == 36
