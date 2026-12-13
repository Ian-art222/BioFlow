from __future__ import annotations

from bioflow.services.nodes import to_mermaid


def test_mermaid_renders_nodes_edges_and_styles() -> None:
    data = {
        "nodes": [
            {"run_id": "run-a", "node": "QC", "version": 1,
             "execution_status": "succeeded", "validity": "valid"},
            {"run_id": "run-b", "node": "Harmony", "version": 2,
             "execution_status": "succeeded", "validity": "invalidated"},
        ],
        "edges": [{"parent": "run-a", "child": "run-b"}],
    }
    text = to_mermaid(data)
    assert text.startswith("flowchart LR")
    assert 'n0["QC v1<br/>succeeded/valid"]' in text
    assert 'n1["Harmony v2<br/>succeeded/invalidated"]' in text
    assert "n0 --> n1" in text
    assert "class n0 valid;" in text
    assert "class n1 invalidated;" in text
