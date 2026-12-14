import json
import re
import subprocess
import sys

from bioflow.services import branches, scaffold
from tests.conftest import make_node, make_run


def extract(html):
    assert html.startswith("<!doctype html>")
    assert "<script src=" not in html and "https://" not in html
    match = re.search(r'<script id="snapshot" type="application/json">(.*?)</script>', html, re.S)
    assert match
    return json.loads(match[1])


def test_offline_graph_scope_and_metadata(session, qc_chain, cli_env):
    branch = branches.create_branch(session, name="candidate", tips=[qc_chain["cluster"]])["branch"]
    revision = session.revision
    result = cli_env("graph", "--format", "html")
    assert result.exit_code == 0, result.output
    data = extract(result.stdout)
    assert data["revision"] == revision
    assert len(data["nodes"]) == 5 and len(data["edges"]) == 4
    assert data["branches"][0]["tips"] == [qc_chain["cluster"]]
    assert data["branches"][0]["id"] == branch["id"]
    assert all("validation_status" in row and "params" not in row for row in data["nodes"])
    graph = extract(cli_env("graph", "--format", "html", "--branch", "candidate").stdout)
    assert len(graph["nodes"]) == 3 and len(graph["edges"]) == 2
    partial = extract(
        cli_env("graph", "--format", "html", "--run", qc_chain["cluster"], "--depth", "1").stdout
    )
    assert {n["run_id"] for n in partial["nodes"]} == {qc_chain["cluster"], qc_chain["harmony"]}
    assert session.revision == revision


def test_html_preserves_literal_labels_and_omits_private_fields(session, cli_env):
    label = "</script><span>用户输入 & A</span>"
    node = make_node(session, "1.数据质控", label)
    make_run(session, node, params={"private": "excluded-parameter"})
    html = cli_env("graph", "--format", "html").stdout
    assert label not in html and "excluded-parameter" not in html
    assert extract(html)["nodes"][0]["node"] == label


def test_portable_empty_graph(tmp_path):
    root = tmp_path / "portable"
    scaffold.init_workspace(root)
    html = subprocess.check_output(
        [sys.executable, str(root / "BioFlow"), "graph", "--format", "html"],
        cwd=tmp_path,
        text=True,
    )
    assert extract(html)["nodes"] == []
    assert not scaffold.init_workspace(root, dry_run=True)["blocked"]
