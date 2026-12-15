from bioflow.core.models import ClaimSpec
from bioflow.services import claims, cleanup
from tests.integration.test_rc2_scope import output


def test_keep_claim_ancestry(session):
    a = output(session)
    b = output(session, "b", [a])
    aid = next(a["id"] for a in session.repo.refs_of_run(b) if a["ref_role"] == "output")
    claims.register(session, ClaimSpec(text="synthetic", links=[dict(
        run_id=b, artifact_id=aid, relation="supports", locator={"section":"table"})]))
    assert not cleanup.collect_archive_candidates(session, run_ids=[a,b])["candidates"]
