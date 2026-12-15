import json
import sqlite3

import pytest

from bioflow.core.errors import ConflictError, SafetyError, StorageError
from bioflow.runtime import Session
from bioflow.services import plans, proposals
from tests.e2e.test_web_review import approved  # noqa: F401
from tests.integration.test_proposals import change  # noqa: F401


def review(web, plan, auth):
    view = proposals.authorized(web, plan["id"], auth["token"])
    page = {k: view[k] for k in ("plan_id", "revision", "digest")}
    proposals.record_review(web, plan["id"], auth["token"], page)


@pytest.mark.parametrize("fault", ["interrupt", "rollback", "lost_ack"])
def test_reopen_without_retry(session, approved, fault):  # noqa: F811
    plan, auth = approved
    revision = session.revision
    committed = fault == "lost_ack"
    with Session.open(project=session.root, interface="web") as web:
        conn = web.db.connection

        class Fault:
            def __getattr__(self, name):
                return getattr(conn, name)

            def execute(self, sql, *args):
                if sql == "COMMIT":
                    if committed:
                        conn.execute(sql)
                    if fault == "interrupt":
                        raise KeyboardInterrupt
                    raise sqlite3.OperationalError("synthetic outage")
                return conn.execute(sql, *args)

        web.db._conn = Fault()
        with pytest.raises(KeyboardInterrupt if fault == "interrupt" else StorageError) as error:
            review(web, plan, auth)
        if fault != "interrupt":
            assert error.value.details["outcome"] == "unknown"

    events = session.repo.events()
    for _ in range(2):
        with Session.open(project=session.root, read_only=True) as current:
            result = proposals.replay(current, plan["id"])
            assert result["reviewed"] is committed
            assert result["status"] == ("applied" if committed else "prepared")
            assert result["changed_fields"] == []
            assert len(result["reviews"]) == int(committed)
            assert current.revision == revision + int(committed)
            assert bool(current.repo.token(auth["token"])["consumed_at"]) is committed
            assert current.repo.events() == events


@pytest.mark.parametrize("reviewed", [True, False])
def test_withdraw_preserves_history(session, change, approved, reviewed, cli_env):  # noqa: F811
    left, right, script, claim = change
    plan, auth = approved
    runs = [session.repo.run(r) for r in (left, right)]
    if reviewed:
        with Session.open(project=session.root, interface="web") as web:
            review(web, plan, auth)
    script.write_text("modified script")
    result = cli_env("--json", "proposal", "replay", plan["id"])
    assert result.exit_code == 0
    data = json.loads(result.stdout)["data"]
    assert data["historical"] == plan["plan"]["preview"]
    assert data["historical"]["inputs"][0]["observed"]["size"] == 5
    assert data["current"]["inputs"][0]["observed"]["size"] == 15
    assert "inputs" in data["changed_fields"]
    assert data["historical_file_contents"] == "unrecoverable"
    assert auth["token"] not in result.stdout
    with pytest.raises(ConflictError):
        proposals.prepare_withdrawal(session, plan["id"], "wrong")
    prepared = cli_env(
        "--json", "proposal", "withdraw", plan["id"], "--digest", data["withdraw_digest"]
    )
    assert prepared.exit_code == 0
    withdrawal = json.loads(prepared.stdout)["data"]
    assert session.repo.plan(plan["id"])["status"] == plan_status(reviewed)
    with pytest.raises(SafetyError):
        plans.approve_plan(session, withdrawal["id"])
    with pytest.raises(SafetyError):
        plans.apply_plan(session, withdrawal["id"])
    plans.apply_plan(session, withdrawal["id"], digest=withdrawal["digest"])
    with pytest.raises(ConflictError):
        plans.apply_plan(session, withdrawal["id"], digest=withdrawal["digest"])
    final = proposals.replay(session, plan["id"])
    assert final["status"] == "withdrawn"
    assert final["reviewed"] is reviewed and final["reviews"] == data["reviews"]
    assert final["withdraw_digest"] is None
    assert final["historical"] == data["historical"]
    assert [session.repo.run(r) for r in (left, right)] == runs
    assert session.repo.claim(claim["id"]) == claim
    assert script.read_text() == "modified script"


def plan_status(reviewed):
    return "applied" if reviewed else "prepared"


def test_unrelated_plan_rejected(session):
    other = plans.prepare_plan(session, kind="other", request={}, plan={})
    with pytest.raises(ConflictError):
        proposals.replay(session, other["id"])
