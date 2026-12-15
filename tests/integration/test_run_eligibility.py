"""Use-specific eligibility must not mutate the four historical run states."""

import pytest

from bioflow.core import state_rules
from bioflow.services import context, nodes
from tests.conftest import make_node, make_run


def accepted(**overrides):
    return (
        dict(
            execution_status="succeeded",
            validity="valid",
            validation_status="passed",
            review_status="accepted",
            evidence={"exit_code": 0},
            input_complete=True,
        )
        | overrides
    )


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"validation_status": "failed"}, "validation_failed"),
        ({"validation_status": "unverified"}, "validation_unverified"),
        ({"review_status": "exploratory"}, "review_exploratory"),
        ({"evidence": {}}, "missing_exit_code"),
        ({"input_complete": False}, "inputs_unknown"),
        ({"evidence": {"exit_code": 1}}, "nonzero_exit_code"),
        ({"review_status": "rejected"}, "review_rejected"),
        ({"execution_status": "failed"}, "execution_not_succeeded"),
        ({"validity": "invalidated"}, "validity_invalidated"),
    ],
)
def test_formal_gate(overrides, reason):
    run = accepted(**overrides)
    result = state_rules.run_eligibility(run, scope="dependencies", has_output=True)
    assert not result["formal_evidence"] and reason in result["reasons"]["formal_evidence"]
    assert result["exploratory"] == (run["review_status"] == "exploratory")
    assert run == accepted(**overrides)


def test_eligibility_requires_live_evidence():
    run = accepted()
    indexed = state_rules.run_eligibility(run)
    assert indexed["scope"] == "index" and indexed["searchable"]
    assert not indexed["reusable"] and not indexed["formal_evidence"]
    assert "files_unchecked" in indexed["reasons"]["reusable"]
    absent = state_rules.run_eligibility(run, scope="dependencies")
    assert "missing_output" in absent["reasons"]["formal_evidence"]
    assert state_rules.run_eligibility(run, scope="dependencies", has_output=True)[
        "formal_evidence"
    ]


def test_inspection_and_index_scopes(session):
    node = make_node(session, "1.数据质控", "eligibility")
    rid = make_run(session, node, outputs=["1.数据质控/out.tsv"])
    result = nodes.inspect_run(session, rid)["eligibility"]
    assert result["reusable"] and result["exploratory"] and not result["formal_evidence"]
    data = context.get_context(session, detail="index")
    assert not data["artifacts_checked"]
    indexed = data["current_runs"][0]["eligibility"]
    assert indexed["scope"] == "index" and not indexed["reusable"]
    nodes.set_validation_status(session, rid, "failed")
    before = session.repo.run(rid)
    result = nodes.inspect_run(session, rid)["eligibility"]
    assert result["searchable"] and not result["reusable"] and not result["formal_evidence"]
    assert "validation_failed" in result["reasons"]["reusable"]
    assert session.repo.run(rid) == before


def test_formal_output_rechecked_without_changing_past(session):
    from bioflow.storage.repositories import Repository

    path = "1.数据质控/result.tsv"
    rid = make_run(session, make_node(session, "1.数据质控", "formal"), outputs=[path])
    with session.write() as tx:
        Repository(tx.conn).update_run(rid, validation_status="passed", review_status="accepted")
        session.event(tx, "fixture_review", target_id=rid)
    before = session.repo.run(rid)
    assert nodes.inspect_run(session, rid)["eligibility"]["formal_evidence"]
    (session.root / path).rename(session.root / "moved.tsv")
    result = nodes.inspect_run(session, rid)["eligibility"]
    assert not result["formal_evidence"] and not result["reusable"]
    assert "missing_on_disk" in result["reasons"]["formal_evidence"]
    assert before == session.repo.run(rid)


def test_script_replaced_before_finish_keeps_insufficient_evidence(session):
    from bioflow.core.models import FinishSpec, RunSpec
    from tests.conftest import write_file

    path = "1.数据质控/analyze.py"
    script = write_file(session.root, path, "v1")
    node = make_node(session, "1.数据质控", "script")
    rid = nodes.register_run(session, node, RunSpec(script={"path": path}))["run"]["id"]
    saved = script.rename(script.with_suffix(".old"))
    write_file(session.root, path, "version two")
    result = nodes.finish_run(session, rid, FinishSpec(exit_code=0))
    assert result["run"]["execution_status"] == "succeeded"
    assert any("证据不足" in warning for warning in result["warnings"])
    saved.replace(script)
    assessed = nodes.inspect_run(session, rid)["eligibility"]
    assert "script_version_unproven" in assessed["reasons"]["reusable"]
    assert not assessed["formal_evidence"]


def test_diamond_ancestor_drift_and_unknown_edges(session):
    from bioflow.services.eligibility import assess_runs
    from tests.conftest import write_file

    script = "1.数据质控/run.py"
    path = write_file(session.root, script, "v1")

    def create(label, parents=None, **kwargs):
        node = make_node(session, "1.数据质控", label)
        return make_run(
            session, node, inputs=parents, outputs=[f"1.数据质控/{label}.txt"], **kwargs
        )

    root = create("root", script=script)
    a, b = create("a", [root]), create("b", [root])
    leaf = create("leaf", [a, b])
    other = create("independent")
    unknown = create("partial", input_complete=False)
    before = session.repo.run(leaf)
    rev = session.revision
    assert nodes.inspect_run(session, leaf)["eligibility"]["reusable"]
    path.write_text("different")
    checks = assess_runs(session, {leaf, other, unknown})
    assert checks[leaf]["review_sources"] == [root]
    assert not checks[leaf]["reusable"]
    assert "upstream_needs_review" in checks[leaf]["reasons"]["reusable"]
    assert checks[other]["reusable"] and not checks[other]["review_sources"]
    assert "inputs_unknown" in checks[unknown]["reasons"]["reusable"]
    (session.root / "1.数据质控/root.txt").write_text("modified upstream output")
    assert nodes.inspect_run(session, leaf)["eligibility"]["review_sources"] == [root]
    assert session.repo.run(leaf) == before and session.revision == rev


def test_optional_input_and_conflicting_script_ids_are_rejected(session):
    from bioflow.core.errors import ConflictError, UsageError
    from bioflow.core.models import ArtifactSpec, RunSpec
    from bioflow.services import artifacts
    from tests.conftest import write_file

    node = make_node(session, "1.数据质控", "bindings")
    path = "1.数据质控/test.py"
    file = write_file(session.root, path, "v1")
    script = artifacts.register_artifact(session, ArtifactSpec(relpath=path, kind="script"))
    spec = RunSpec(script={"path": path, "artifact_id": script["id"]})
    rid = nodes.register_run(session, node, spec)["run"]["id"]
    assert session.repo.refs_of_run(rid)[0]["id"] == script["id"]
    rev = session.revision
    with pytest.raises(UsageError, match="required"):
        nodes.register_run(session, node, RunSpec(inputs=[{"run_id": rid, "required": False}]))
    with pytest.raises(ConflictError, match="脚本"):
        nodes.register_run(
            session, node, RunSpec(script={"path": "other", "artifact_id": script["id"]})
        )
    file.write_text("another version")
    with pytest.raises(ConflictError, match="脚本"):
        nodes.register_run(session, node, spec)
    assert session.revision == rev


def test_input_identity_requires_consistent_path(session):
    from bioflow.core.errors import ConflictError
    from bioflow.core.models import RunSpec

    node = make_node(session, "1.数据质控", "explicit")
    parent = make_run(session, node, outputs=["1.数据质控/real.tsv"])
    aid = session.repo.refs_of_run(parent)[0]["id"]
    with pytest.raises(ConflictError):
        nodes.register_run(
            session, node, RunSpec(inputs=[{"artifact_id": aid, "relpath": "other.tsv"}])
        )
