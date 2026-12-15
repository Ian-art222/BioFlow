"""Fresh copy, independent readers, existing approvals and an upstream change."""

import json
import shutil

import pytest
from scripts.readonly_acceptance import snapshot

from bioflow.core.errors import ConflictError
from bioflow.runtime import Session
from bioflow.services import claim_review, overview, package, plans, proposals
from tests.integration.test_proposals import change  # noqa: F401


def test_review_on_fresh_copy(session, change, tmp_path):  # noqa: F811
    before, after, script, claim = change
    session.close()
    original = snapshot(session.root)
    root = shutil.copytree(session.root, tmp_path / "fresh")
    path = script.relative_to(session.root)
    initial = snapshot(root)
    with Session.open(project=root, read_only=True) as reader:
        (target,) = claim_review.page(reader)["items"]
        (detail,) = claim_review.page(reader, version_id=target["id"])["items"]
        assert target["id"] == claim["id"]
        figure = detail["links"][0]["run_id"]
        assert figure == claim["links"][0]["run_id"]
        assert claim_review.page(reader, path=str(path))["items"] == [target]
        view = proposals.preview(reader, before, after)
    assert initial == snapshot(root)
    with Session.open(project=root) as writer:
        plan = proposals.prepare(writer, before, after, view["digest"])
        auth = plans.approve_plan(writer, plan["id"])
    with Session.open(project=root, interface="web") as web:
        current = proposals.authorized(web, plan["id"], auth["token"])
        page = {k: current[k] for k in ("plan_id", "revision", "digest")}
        (root / path).write_text("synthetic replacement")
        revision = web.revision
        with pytest.raises(ConflictError):
            proposals.record_review(web, plan["id"], auth["token"], page)
        assert web.revision == revision and web.repo.plan(plan["id"])["status"] == "prepared"
        assert not web.repo.token(auth["token"])["consumed_at"]
    final = snapshot(root)
    with Session.open(project=root, read_only=True) as reader:
        (row,) = overview.impact(reader, path=str(path))["claims"]
        assert row["version_id"] == target["id"] and not row["formal_support"]
        assert proposals.redo(reader, [figure])["redo"] == [before, figure]
        trace = tmp_path / "trace.json"
        trace.write_text(json.dumps(package.build(reader, target["id"])))
    result = package.verify_file(trace)
    assert result["verified"] and result["issues"] and not result["recomputable"]
    assert snapshot(root) == final and snapshot(session.root) == original
