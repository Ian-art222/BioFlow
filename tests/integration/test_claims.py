import json

import pytest
from pydantic import ValidationError

from bioflow.core.errors import ConflictError
from bioflow.core.models import ClaimSpec
from bioflow.services import claims
from tests.conftest import make_node, make_run


def evidence(session, name, relation="supports"):
    run = make_run(
        session, make_node(session, "1.数据质控", name), outputs=[f"1.数据质控/{name}.tsv"]
    )
    aid = session.repo.refs_of_run(run)[0]["id"]
    return dict(run_id=run, artifact_id=aid, relation=relation, locator={"section": name})


def test_many_to_many_and_new_version(session, cli_env, tmp_path):
    a = evidence(session, "one")
    b = evidence(session, "two", "opposes")
    edges = session.repo.dependency_edges()
    first = claims.register(session, ClaimSpec(text="initial", links=[a, b]))
    assert first["review_status"] == "exploratory"
    assert first["links"][1]["relation"] == "opposes"
    assert first["links"][0]["run_version"] == 1
    assert first["links"][0]["fingerprint"]
    second = claims.register(session, ClaimSpec(text="another", links=[a]))
    assert {r["id"] for r in claims.for_artifact(session, a["artifact_id"])} == {
        first["id"],
        second["id"],
    }
    with session.write() as tx:
        tx.conn.execute(
            "UPDATE decisions SET review_status='accepted',reviewer='human' WHERE id=?",
            (first["id"],),
        )
        session.event(tx, "synthetic")
    spec = dict(
        text="narrower",
        supersedes_id=first["id"],
        links=[{**a, "relation": "limits"}, {**b, "relation": "unverified"}],
    )
    path = tmp_path / "claim.json"
    path.write_text(json.dumps(spec))
    revised = json.loads(cli_env("--json", "claim", "register", "--spec", str(path)).stdout)["data"]
    assert revised["version"] == 2 and revised["claim_id"] == first["claim_id"]
    assert revised["review_status"] == "exploratory"
    assert session.repo.claim(first["id"])["reviewer"] == "human"
    assert session.repo.claim(first["id"])["review_status"] == "accepted"
    assert {r["id"] for r in claims.for_artifact(session, a["artifact_id"])} == {
        revised["id"],
        second["id"],
    }
    assert session.repo.dependency_edges() == edges
    assert session.repo.events(target_id=revised["id"])[0]["action"] == "claim_registered"
    with pytest.raises(ConflictError):
        claims.register(session, ClaimSpec(**spec))


def test_source_mismatch_and_forged_review(session):
    a, b = evidence(session, "one"), evidence(session, "two")
    rev = session.revision
    with pytest.raises(ValidationError):
        ClaimSpec(text="test", links=[a], review_status="accepted")
    with pytest.raises(ConflictError):
        claims.register(
            session, ClaimSpec(text="bad", links=[{**a, "artifact_id": b["artifact_id"]}])
        )
    assert session.revision == rev and not session.repo.claims()
