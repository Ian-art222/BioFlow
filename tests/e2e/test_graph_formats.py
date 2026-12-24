import json
import subprocess
import sys

from bioflow.services import branches, scaffold
from tests.conftest import make_node, make_run


def test_json_graph_scope_and_metadata(session, qc_chain, cli_env):
    branch = branches.create_branch(session, name="candidate", tips=[qc_chain["cluster"]])["branch"]
    revision = session.revision
    result = cli_env("graph", "--format", "json")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert len(data["nodes"]) == 5 and len(data["edges"]) == 4
    assert session.repo.tips(branch["id"]) == [qc_chain["cluster"]]
    assert all("validation_status" in row and "params" not in row for row in data["nodes"])
    graph = json.loads(cli_env("graph", "--format", "json", "--branch", "candidate").stdout)
    assert len(graph["nodes"]) == 3 and len(graph["edges"]) == 2
    partial = json.loads(
        cli_env("graph", "--format", "json", "--run", qc_chain["cluster"], "--depth", "1").stdout
    )
    assert {n["run_id"] for n in partial["nodes"]} == {qc_chain["cluster"], qc_chain["harmony"]}
    assert session.revision == revision


def test_json_preserves_literal_labels_and_omits_private_fields(session, cli_env):
    label = "</script><span>用户输入 & A</span>"
    node = make_node(session, "1.数据质控", label)
    make_run(session, node, params={"private": "excluded-parameter"})
    raw = cli_env("graph", "--format", "json").stdout
    assert "excluded-parameter" not in raw
    assert json.loads(raw)["nodes"][0]["node"] == label


def test_portable_empty_graph(tmp_path):
    root = tmp_path / "portable"
    scaffold.init_workspace(root)
    raw = subprocess.check_output(
        [sys.executable, str(root / "BioFlow"), "graph", "--format", "json"],
        cwd=tmp_path,
        text=True,
    )
    assert json.loads(raw)["nodes"] == []
    assert not (root / "BioFlow/bioflow/templates/graph.html").exists()
    assert (root / "BioFlow/bioflow/web/dag.js").is_file()
    assert not scaffold.init_workspace(root, dry_run=True)["blocked"]
