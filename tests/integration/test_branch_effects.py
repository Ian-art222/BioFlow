import json

import pytest

from bioflow.core.models import FinishSpec, RunSpec
from bioflow.services import branches, nodes
from tests.conftest import make_node


def branch(session, name, results, **changes):
    node = make_node(session, "1.数据质控", name)
    rid = nodes.register_run(session, node, RunSpec(method=name, input_complete=True))["run"]["id"]
    comparison = dict(
        samples=["a", "b"],
        contrast=["trial", "control"],
        background="set-1",
        annotation="v1",
        statistic="log2 ratio; FDR<0.05",
        results=results,
    )
    comparison.update(changes)
    nodes.finish_run(session, rid, FinishSpec(exit_code=0, evidence={"comparison": comparison}))
    branches.create_branch(session, name=name, tips=[rid])
    return rid


def test_pairwise_deltas_do_not_pick_a_winner(session, cli_env):
    a = branch(
        session,
        "left",
        {"x": {"effect": "0.3", "significant": False}, "y": {"effect": 0, "significant": True}},
    )
    b = branch(
        session,
        "right",
        {"x": {"effect": "-0.2", "significant": True}, "z": {"effect": 1, "significant": False}},
        samples=["b", "a"],
    )
    before = session.revision
    view = json.loads(cli_env("--json", "branch", "compare", "left", "right").stdout)["data"]
    (pair,) = view["comparisons"]
    assert pair["comparable"] and pair["runs"] == [a, b]
    assert pair["only_left"] == ["y"] and pair["only_right"] == ["z"]
    rows = {r["id"]: r for r in pair["effects"]}
    assert rows["x"]["delta"] == "-0.5" and rows["x"]["direction_changed"]
    assert rows["x"]["left"] == "not_significant" and rows["y"]["right"] == "missing"
    assert rows["z"]["right"] == "not_significant" and "delta" not in rows["z"]
    assert "winner" not in view and session.revision == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("samples", ["a"]),
        ("contrast", ["control", "trial"]),
        ("annotation", "v2"),
        ("background", "set-2"),
        ("statistic", "other"),
        ("annotation", ""),
    ],
)
def test_incomparable_has_reason_without_effects(session, field, value):
    branch(session, "left", {})
    branch(session, "right", {}, **{field: value})
    (pair,) = branches.compare_branches(session, ["left", "right"])["comparisons"]
    assert not pair["comparable"] and field in pair["reasons"] and "effects" not in pair
