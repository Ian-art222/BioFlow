from __future__ import annotations

import pytest

from bioflow.core.errors import ConflictError, SafetyError
from bioflow.runtime import Session
from bioflow.services import branches as branches_service
from bioflow.services import plans as plans_service
from tests.conftest import make_node, make_run, write_file


@pytest.fixture
def three_way(session: Session) -> dict[str, object]:
    """QC_v2 -> {Harmony, CCA, RPCA} as three exploratory branches."""
    write_file(session.root, "1.数据质控/1.Script/02.Script-QC.R", "# synthetic")
    node_qc = make_node(session, "1.数据质控", "QC")
    qc = make_run(
        session,
        node_qc,
        params={"min_cells": 5},
        outputs=["1.数据质控/4.Result/qc_v2.tsv"],
        script="1.数据质控/1.Script/02.Script-QC.R",
    )
    results = {"qc": qc, "node_qc": node_qc}
    for method, out in (
        ("Harmony", "harmony_v1.tsv"),
        ("CCA", "cca_v1.tsv"),
        ("RPCA", "rpca_v1.tsv"),
    ):
        node = make_node(session, "2.细胞聚类", method, method)
        run = make_run(
            session,
            node,
            inputs=[qc],
            params={"theta": 2},
            outputs=[f"2.细胞聚类/4.Result/{out}"],
            method=method,
        )
        results[method.lower()] = run
        results[f"node_{method.lower()}"] = node
        branches_service.create_branch(session, name=method.lower(), tips=[run])
    return results


def test_accept_does_not_prune_siblings(session: Session, three_way: dict) -> None:
    accepted = branches_service.accept_branch(session, "harmony")
    assert accepted["branch"]["status"] == "accepted"
    for name in ("cca", "rpca"):
        branch = session.repo.branch_by_name(name)
        assert branch["status"] == "exploratory"
    for key in ("harmony", "cca", "rpca"):
        assert session.repo.run(three_way[key])["review_status"] == "exploratory"


def test_accept_requires_valid_tips(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    failed = make_run(session, node, status="failed")
    branches_service.create_branch(session, name="failed-branch", tips=[failed])
    with pytest.raises(ConflictError):
        branches_service.accept_branch(session, "failed-branch")


def test_prune_keeps_shared_upstream_and_files(session: Session, three_way: dict) -> None:
    branches_service.accept_branch(session, "harmony")
    preview = branches_service.preview_prune(session, ["cca", "rpca"])
    assert preview["executable"] is True
    assert preview["conflicts"] == []
    shared_ids = {r["id"] for r in preview["shared_runs_preserved"]}
    assert three_way["qc"] in shared_ids
    reject_ids = {r["id"] for r in preview["runs_to_reject"]}
    assert reject_ids == {three_way["cca"], three_way["rpca"]}

    result = branches_service.prepare_prune(session, ["cca", "rpca"])
    assert result["blocked"] is False
    plans_service.apply_plan(
        session, result["plan"]["id"], digest=result["plan"]["digest"]
    )
    assert session.repo.branch_by_name("cca")["status"] == "rejected"
    assert session.repo.run(three_way["cca"])["review_status"] == "rejected"
    assert session.repo.run(three_way["qc"])["validity"] == "valid"
    # nothing deleted
    assert (session.root / "2.细胞聚类/4.Result/cca_v1.tsv").exists()


def test_prune_refuses_when_kept_branch_depends_on_target(
    session: Session, three_way: dict
) -> None:
    # a branch ending at QC itself; pruning it would break every kept branch
    branches_service.create_branch(session, name="qc-branch", tips=[three_way["qc"]])
    result = branches_service.prepare_prune(session, ["qc-branch"])
    assert result["blocked"] is True
    conflicts = result["preview"]["conflicts"]
    assert any(c["type"] == "kept_branch_depends_on_target_tip" for c in conflicts)


def test_prune_refuses_accepted_branch(session: Session, three_way: dict) -> None:
    branches_service.accept_branch(session, "harmony")
    with pytest.raises(SafetyError):
        branches_service.preview_prune(session, ["harmony"])


def test_unowned_dependent_blocks_prune(session: Session, three_way: dict) -> None:
    node = make_node(session, "2.细胞聚类", "Extra")
    extra = make_run(
        session,
        node,
        inputs=[three_way["cca"]],
        outputs=["2.细胞聚类/4.Result/extra.tsv"],
    )
    preview = branches_service.preview_prune(session, ["cca"])
    assert any(c["type"] == "unowned_dependent" and c["run_id"] == extra for c in preview["conflicts"])
    assert preview["executable"] is False


def test_branch_compare_reports_facts(session: Session, three_way: dict) -> None:
    comparison = branches_service.compare_branches(session, ["harmony", "cca", "rpca"])
    assert len(comparison["branches"]) == 3
    harmony = next(b for b in comparison["branches"] if b["branch"] == "harmony")
    tip = next(r for r in harmony["runs"] if r["node"] == "Harmony")
    assert tip["method"] == "Harmony"
    assert tip["params"] == {"theta": 2}
    assert tip["outputs"] == ["2.细胞聚类/4.Result/harmony_v1.tsv"]


def test_accept_via_mcp_style_token(session: Session, three_way: dict) -> None:
    prepared = branches_service.prepare_accept(session, "harmony")
    token = plans_service.approve_plan(session, prepared["plan"]["id"])
    result = plans_service.apply_plan(
        session, prepared["plan"]["id"], digest=token["digest"], token=token["token"]
    )
    assert result["branch"]["status"] == "accepted"
    # token is single-use
    with pytest.raises(ConflictError):
        plans_service.apply_plan(
            session, prepared["plan"]["id"], digest=token["digest"], token=token["token"]
        )
