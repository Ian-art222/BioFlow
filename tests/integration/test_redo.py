import itertools
import json

from bioflow.core.redo import required
from bioflow.services import nodes, proposals
from tests.conftest import make_node, make_run


def subsets(items):
    return [set(c) for n in range(len(items) + 1) for c in itertools.combinations(items, n)]


def test_exhaustive_small_dags():
    vertices = list("abcd")
    choices = subsets(vertices)
    for edges in subsets(list(itertools.combinations(vertices, 2))):
        for cached in choices:
            for targets in ({"d"}, {"b", "d"}, {"c", "d"}):
                actual, stopped = required(targets, edges, cached)
                best = next(
                    s
                    for s in choices
                    if targets <= s | cached and all(a in s | cached for a, b in edges if b in s)
                )
                assert set(actual) == best and len(actual) == len(best)
                assert set(stopped) <= cached
                assert all(actual.index(a) < actual.index(b) for a, b in edges if {a, b} <= best)


def test_shared_parent_and_live_identity(session, cli_env):
    def run(name, parents):
        return make_run(
            session,
            make_node(session, "1.数据质控", name),
            inputs=parents,
            outputs=[f"1.数据质控/{name}.tsv"],
        )

    a = run("a", [])
    shared = run("shared", [a])
    ends = [run(name, [shared]) for name in ("b", "c")]
    nodes.set_validation_status(session, shared, "passed")
    revision = session.revision
    data = proposals.redo(session, ends)
    assert data["reuse"] == [shared] and set(data["redo"]) == set(ends)
    assert "cost_unknown" in data["uncertainties"]
    assert "alternatives_not_evaluated" in data["uncertainties"]
    assert json.loads(cli_env("--json", "proposal", "redo", *ends).stdout)["data"] == data
    (session.root / "1.数据质控/a.tsv").write_text("different")
    changed = proposals.redo(session, [*ends, ends[0]])
    assert changed["redo"][:2] == [a, shared] and len(changed["redo"]) == 4
    assert not changed["reuse"] and session.revision == revision


def test_missing_relationship_not_silently_reusable(session):
    rid = make_run(session, make_node(session, "1.数据质控", "gap"), input_complete=False)
    nodes.set_validation_status(session, rid, "passed")
    report = proposals.redo(session, [rid])
    assert report["unknown_inputs"] == [rid] and "inputs_unknown" in report["uncertainties"]
    assert report["redo"] == [rid] and not report["reuse"]
