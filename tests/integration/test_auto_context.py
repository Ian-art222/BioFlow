import json

import pytest

from bioflow.core.errors import UsageError
from bioflow.core.ids import canonical_json
from bioflow.services import context
from tests.integration.test_task_context import save


def auto(session, **opts):
    return context.get_context(session, detail="auto", session_key="active", **opts)


@pytest.mark.parametrize(
    ("task", "view"),
    [
        ("列出运行版本", "index"),
        ("核对产物文件是否缺失", "summary"),
        ("Compare parameters", "compact"),
        ("查看策略和来源", "full"),
        ("继续上次的工作", "task"),
    ],
)
def test_auto_uses_task_and_reports_actual_view(session, qc_chain, task, view):
    save(session, task=task, run_ids=[qc_chain["cluster"]])
    result = auto(session)
    assert result["selected_detail"] == view
    assert len(canonical_json(result)) <= 3000
    if view == "task":
        assert result["current_runs"][0]["run_id"] == qc_chain["cluster"]
    if view == "index":
        assert not result["artifacts_checked"]
    if view == "summary":
        assert result["current_artifacts"] and "params" not in result["current_runs"][0]
    if view == "compact":
        assert "params" in result["current_runs"][0]
    if view == "full":
        assert "applicable_policy" in result


def test_auto_query_and_cursor(session, qc_chain, cli_env):
    first = auto(session, top_k=1)
    assert first["selected_detail"] == "index"
    assert (
        auto(session, top_k=1, cursor=first["next_cursor"])["current_runs"] != first["current_runs"]
    )
    with pytest.raises(UsageError):
        context.get_context(
            session, detail="index", session_key="active", top_k=1, cursor=first["next_cursor"]
        )
    save(session, task="查参数")
    result = auto(session, query="deg_v1.csv")
    assert (
        result["selected_detail"] == "summary"
        and result["current_runs"][0]["run_id"] == qc_chain["deg"]
    )
    assert not auto(session, query="missing-xxxx")["current_runs"]
    cli = cli_env("--json", "context", "--detail", "auto", "--session-key", "active")
    assert json.loads(cli.stdout)["data"]["selected_detail"] == "compact"


def test_auto_refresh_can_change_views(session, qc_chain):
    first = auto(session, since="start")
    assert auto(session, since=first["token"])["kind"] == "unchanged"
    save(session, task="检查文件")
    second = auto(session, since=first["token"])
    assert second.get("context", second.get("set"))["selected_detail"] == "summary"
    assert auto(session, since=second["token"])["kind"] == "unchanged"
    assert auto(session, since="start", max_chars=1400)["kind"] == "snapshot"
