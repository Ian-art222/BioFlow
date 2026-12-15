import pytest

from bioflow.core.errors import ConflictError
from bioflow.core.models import ClaimSpec
from bioflow.services import branches, claim_review, claims, overview, package, project
from tests.integration.test_rc2_scope import output


def test_upstream(session):
    a = output(session)
    b = output(session, "b", [a])
    branches.create_branch(session, name="tip", tips=[b])
    overview.dashboard(session)
    f = session.root / "1.数据质控/a.tsv"
    f.rename(f.with_suffix(".old"))
    f.write_text("changed")
    assert not branches.list_branches(session)[0]["usable"]
    assert not project.project_status(session)["branches"][0]["usable"]
    assert not overview.dashboard(session)["branches"][0]["usable"]
    with pytest.raises(ConflictError):
        branches.accept_branch(session, "tip")


def test_gaps(session):
    links = []
    for name in ("X", "Y"):
        rid = output(session, name)
        aid = session.repo.refs_of_run(rid)[0]["id"]
        links.append(dict(run_id=rid, artifact_id=aid, relation="supports",
                          locator={"section": "table"}, scope=[name]))
    claim = claims.register(session, ClaimSpec(text="synthetic", scope=["X","Y","Z"], links=links))
    (session.root / "1.数据质控/X.tsv").write_text("other")
    row = claim_review.page(session, version_id=claim["id"])["items"][0]
    assert row["scope_gaps"] == ["Z"]
    assert row["usable_scope_gaps"] == ["X", "Z"]
    assert "X" in row["formal_scope_gaps"] and "Z" in row["formal_scope_gaps"]
    data = package.build(session, claim["id"])
    assert package.verify(data)["scope_mapping"] == "known"
    assert data["manifest"]["target"]["scope_count"] == 3
