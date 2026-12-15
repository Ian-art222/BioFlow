"""Registration of a new sink must stay local even in a large project."""

import pytest

from bioflow.core.errors import ConflictError, NotFoundError
from bioflow.core.models import RunSpec
from bioflow.services import discovery, nodes
from tests.conftest import make_node, make_run


def test_register_reads_only_declared_inputs(session, monkeypatch):
    monkeypatch.delenv("BIOFLOW_GRAPH_FAST", raising=False)
    node = make_node(session, "1.数据质控", "step")
    parent = make_run(session, node)
    sql = []
    spec = RunSpec(inputs=[{"run_id": parent}], idempotency_key="retry")
    session.db.connection.set_trace_callback(sql.append)
    try:
        row = nodes.register_run(session, node, spec)["run"]
        revision = session.revision
        other = nodes.register_run(session, node, spec)
    finally:
        session.db.connection.set_trace_callback(None)
    assert other["replayed"] and other["run"]["id"] == row["id"]
    assert revision == session.revision and row["version"] == 2
    assert session.repo.dependency_edges() == [(parent, row["id"])]
    assert not [q for q in sql if "from run_dependencies" in q.lower() and "where" not in q.lower()]


@pytest.mark.parametrize("fast", ["0", "1"])
def test_invalid_edges_rollback(session, monkeypatch, fast):
    monkeypatch.setenv("BIOFLOW_GRAPH_FAST", fast)
    node = make_node(session, "1.数据质控", "step")
    a = make_run(session, node)
    b = make_run(session, node, inputs=[a])
    revision = session.revision
    with pytest.raises(NotFoundError):
        nodes.register_run(session, node, RunSpec(inputs=[{"run_id": "missing"}]))
    monkeypatch.setattr(nodes, "new_id", lambda: a)
    for parent in (a, b):
        with pytest.raises(ConflictError):
            nodes.register_run(session, node, RunSpec(inputs=[{"run_id": parent}]))
    assert revision == session.revision and session.repo.max_version(node) == 2


@pytest.mark.parametrize(
    "pairs", [[("a", "a")], [("a", "b"), ("b", "c"), ("c", "a")], [("x", "a")]]
)
def test_batch_validated_before_writes(pairs):
    actions = {
        "runs": [{"script": k} for k in ("a", "b", "c")],
        "dependencies": [{"producer": a, "consumer": b} for a, b in pairs],
    }
    with pytest.raises(ConflictError):
        discovery._validate_batch(actions)
