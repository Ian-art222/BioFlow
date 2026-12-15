from bioflow.core.models import ClaimSpec
from bioflow.services import claims, overview
from tests.conftest import make_node, make_run


def link(session, rid, scope=None, panel=None):
    aid = next(a["id"] for a in session.repo.refs_of_run(rid) if a["ref_role"] == "output")
    return dict(
        run_id=rid,
        artifact_id=aid,
        relation="supports",
        scope=scope or [],
        locator=dict(section="results", panel=panel),
    )


def test_only_dependent_claims_and_distinct_support(session):
    def run(name, inputs=None):
        return make_run(
            session,
            make_node(session, "1.数据质控", name),
            inputs=inputs,
            outputs=[f"1.数据质控/{name}.tsv"],
        )

    source = run("source")
    a, b, c = run("a", [source]), run("b", [source]), run("c")
    affected = claims.register(
        session, ClaimSpec(text="linked", links=[link(session, x) for x in (a, b, c)])
    )
    claims.register(session, ClaimSpec(text="unrelated", links=[link(session, c)]))
    path = "1.数据质控/source.tsv"
    assert not overview.impact(session, path=path)["claims"]
    rev = session.revision
    (session.root / path).write_text("new data")
    (row,) = overview.impact(session, path=path)["claims"]
    assert row["version_id"] == affected["id"]
    assert {item["run_id"] for item in row["affected"]} == {a, b}
    assert {item["link_id"] for item in row["affected"]} == {x["id"] for x in affected["links"][:2]}
    assert row["independent_support"] == [affected["links"][2]["id"]]
    assert not row["formal_support"] and row["needs_review"]
    assert session.revision == rev
    (session.root / "1.数据质控/c.tsv").unlink()
    assert not overview.impact(session, path=path)["claims"][0]["independent_support"]


def test_style_is_not_a_numeric_change_and_scope_is_explicit(session):
    path = "1.数据质控/plot.svg"
    rid = make_run(session, make_node(session, "1.数据质控", "chart"), outputs=[path])
    claim = claims.register(
        session,
        ClaimSpec(
            text="all groups verified",
            scope=["A", "B", "C"],
            links=[link(session, rid, ["A"], "p1")],
        ),
    )
    assert claims.scope_gaps(claim) == ["B", "C"]
    (session.root / path).write_text("<svg>style</svg>")
    (row,) = overview.impact(session, path=path)["claims"]
    (changed,) = row["affected"]
    assert changed["kind"] == "figure" and changed["numeric_change"] == "unknown"
    assert changed["panel"] == "p1" and row["needs_review"]
    assert row["scope_gaps"] == ["B", "C"]
    assert session.repo.claim(claim["id"])["text"] == "all groups verified"
