import json
from contextlib import contextmanager
from http.client import HTTPConnection
from threading import Thread

import pytest

from bioflow.core.errors import ConflictError, SafetyError
from bioflow.services import nodes, plans, proposals
from bioflow.web.server import open_server
from tests.e2e.test_web import fetch
from tests.integration.test_proposals import change  # noqa: F401


@pytest.fixture
def approved(session, change):  # noqa: F811
    left, right, _, _ = change
    view = proposals.preview(session, left, right)
    with pytest.raises(ConflictError):
        proposals.prepare(session, left, right, "wrong")
    plan = proposals.prepare(session, left, right, view["digest"])
    auth = plans.approve_plan(session, plan["id"])
    return plan, auth


@contextmanager
def review_server(session, auth):
    with open_server(
        session.root, 0, review_token=auth["token"], review_plan=auth["plan_id"]
    ) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(3)


def submit(server, page, origin=None):
    conn = HTTPConnection(*server.server_address, timeout=5)
    try:
        conn.request(
            "POST",
            "/api/review",
            json.dumps(page),
            {"Content-Type": "application/json", "Origin": origin or server.origin},
        )
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


def test_single_scoped_review_only(session, approved):
    plan, auth = approved
    rev = session.revision
    with pytest.raises(SafetyError):
        open_server(session.root, 0, review_plan=plan["id"])
    with pytest.raises(ConflictError):
        plans.approve_plan(session, plan["id"])
    with review_server(session, auth) as server:
        status, raw = fetch(server, "/api/review")
        assert status == 200 and auth["token"].encode() not in raw
        page = json.loads(raw)
        assert (
            page["plan_id"] == plan["id"]
            and page["preview"]["digest"] == plan["request"]["preview_digest"]
        )
        request = {k: page[k] for k in ("plan_id", "digest", "revision")}
        assert submit(server, request, "http://other.invalid")[0] == 403
        assert submit(server, {**request, "digest": "wrong"})[0] == 409
        assert submit(server, {**request, "revision": rev - 1})[0] == 409
        assert submit(server, {**request, "kind": "purge"})[0] == 400
        assert session.revision == rev
        status, result = submit(server, request)
        assert status == 200 and result["status"] == "reviewed"
        assert submit(server, request)[0] == 409
    assert session.revision == rev + 1 and session.repo.token(auth["token"])["consumed_at"]
    assert session.repo.plan(plan["id"])["status"] == "applied"
    assert session.repo.run(plan["request"]["after"])["review_status"] == "exploratory"


@pytest.mark.parametrize("change_kind", ["file", "revision", "expiry"])
def test_concurrent_change_and_expiry(session, approved, change, change_kind):  # noqa: F811
    plan, auth = approved
    with review_server(session, auth) as server:
        page = json.loads(fetch(server, "/api/review")[1])
        if change_kind == "file":
            change[2].write_text("outdated")
        elif change_kind == "revision":
            nodes.set_validation_status(session, change[0], "passed")
        else:
            with session.write(bump_revision=False) as tx:
                tx.conn.execute("UPDATE plan_tokens SET expires_at='2000-01-01T00:00:00Z'")
                session.event(tx, "synthetic")
        rev = session.revision
        assert submit(server, {k: page[k] for k in ("plan_id", "digest", "revision")})[0] == 409
        assert session.revision == rev and not session.repo.token(auth["token"])["consumed_at"]


def test_wrong_scope_not_enabled(session, change):  # noqa: F811
    plan = nodes.invalidate_run(session, change[0], "test")["plan"]
    auth = plans.approve_plan(session, plan["id"])
    with pytest.raises(SafetyError):
        open_server(session.root, 0, review_plan=plan["id"], review_token=auth["token"])


def test_browser_records_review_once(session, approved):
    import os
    import time

    from tests.e2e.web_tabs import check_tabs

    if not os.getenv("BIOFLOW_TEST_GECKODRIVER"):
        pytest.skip("local browser required")

    def exercise(request, url):
        request("/url", {"url": url})

        def wait(expr):
            for _ in range(100):
                if request("/execute/sync", {"script": "return " + expr, "args": []}):
                    return
                time.sleep(0.1)
            raise AssertionError(expr)

        wait("document.querySelector('#proposalReview')?.innerText.includes('trial conclusion')")
        request(
            "/execute/sync",
            {"script": "document.querySelector('#recordReview').click()", "args": []},
        )
        wait("document.querySelector('#reviewOutcome').innerText.includes('已记录')")

    plan, auth = approved
    with review_server(session, auth) as server:
        check_tabs(server.origin, exercise_tabs=exercise)
    assert session.repo.plan(plan["id"])["status"] == "applied"
    assert len([e for e in session.repo.events() if e["action"] == "proposal_reviewed"]) == 1
