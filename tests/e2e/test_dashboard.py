from bioflow.mcp import tools
from bioflow.services import branches
from tests.conftest import make_node, make_run, write_file
from tests.e2e.test_dependency_versions import call
from tests.e2e.test_html_graph import extract

FILE = "1.数据质控/4.Result/qc_v1.rds"


def test_file_trace(cli_env, session, qc_chain):
    branch = branches.create_branch(session, name="main", tips=[qc_chain["deg"]])["branch"]
    rev = session.revision
    write_file(session.root, FILE, "changed content")
    result = call(cli_env, "impact", "--path", FILE)
    assert result["files"][0]["status"] == "modified"
    assert set(result["direct_ids"]) == {qc_chain["qc"], qc_chain["harmony"]}
    assert set(result["downstream_ids"]) == {
        qc_chain["cluster"],
        qc_chain["annotation"],
        qc_chain["deg"],
    }
    assert result["branch_ids"] == [branch["id"]]
    assert len(result["module_ids"]) == 2
    assert session.revision == rev and all(r["validity"] == "valid" for r in session.repo.runs())


def test_impact_dedup_and_move(cli_env, session, qc_chain):
    write_file(session.root, "1.数据质控/new.txt")
    (session.root / FILE).rename(session.root / "1.数据质控/moved.rds")
    (session.root / "2.细胞聚类/4.Result/cluster_v1.rds").unlink()
    result = call(cli_env, "impact")
    # The fixture also registers an absent script.
    assert len(result["files"]) == 4
    assert any(f["status"] == "missing" and f["path"].endswith(".R") for f in result["files"])
    assert len(result["direct_ids"]) + len(result["downstream_ids"]) == 5
    assert not set(result["direct_ids"]) & set(result["downstream_ids"])
    one = call(cli_env, "impact", "--path", FILE)
    assert one["files"][0]["status"] == "moved"
    assert one["files"][0]["path"] == "1.数据质控/moved.rds"
    assert call(cli_env, "impact", "--path", "1.数据质控/new.txt")["direct_ids"] == []
    assert cli_env("--json", "impact", "--path", "../external").exit_code


def test_dashboard_offline(cli_env, session, qc_chain):
    node = make_node(session, "1.数据质控", "</script><img src=x>")
    uid = make_run(session, node, params={"private": "password-value"})
    write_file(session.root, FILE, "changed content")
    rev = session.revision
    html = cli_env("dashboard", "--format", "html").stdout
    assert "password-value" not in html and "</script><img" not in html
    assert str(session.root) not in html and "innerHTML" not in html
    data = extract(html)
    assert data["counts"]["runs"] == 6 and data["project"]["revision"] == rev
    assert len(data["runs"]) == 6 and "progress" in data["documents"]
    assert uid not in data["impact"]["direct_ids"] + data["impact"]["downstream_ids"]
    assert len(data["edges"]) == 4
    assert session.revision == rev


def test_mcp_summary_and_paging(session, qc_chain):
    write_file(session.root, FILE, "changed content")
    rev = session.revision
    data = tools.get_dashboard(session.root)["data"]
    assert data["impact_counts"]["affected"] == 5 and "runs" not in data
    result = tools.get_file_impact(session.root, path=FILE, limit=2)["data"]
    assert result["next_offset"] == 2 and len(result["items"]) == 2
    assert not tools.get_file_impact(session.root, path="/tmp/private")["ok"]
    assert session.revision == rev


def test_empty_dashboard(session, cli_env):
    assert extract(cli_env("dashboard", "--format", "html").stdout)["runs"] == []
    assert call(cli_env, "impact")["files"] == []


def test_scope_does_not_cut_off_cross_module_edges(cli_env, session, qc_chain):
    write_file(session.root, FILE, "new")
    result = call(cli_env, "impact", "-m", "1.数据质控")
    assert result["counts"]["affected"] == 5
    assert result["via"][qc_chain["deg"]] == qc_chain["cluster"]
    assert result["via"][qc_chain["cluster"]] == qc_chain["harmony"]
    assert "可能" in cli_env("impact", "-m", "1.数据质控").stdout
    assert "文件变化" in cli_env("dashboard").stdout


def test_revision_and_incomplete_on_dashboard(cli_env, session, qc_chain):
    from bioflow.services import plans

    plan = call(
        cli_env,
        "dependency",
        "revise",
        qc_chain["cluster"],
        "--remove",
        qc_chain["harmony"],
        "--reason",
        "private-note",
        "--prepare",
    )
    new = plans.apply_plan(session, plan["id"], digest=plan["digest"])["run_id"]
    html = cli_env("dashboard", "--format", "html").stdout
    data = extract(html)
    assert "private-note" not in html
    assert data["revision_count"] == 1 and data["incomplete_count"] == 1
    row = next(r for r in data["runs"] if r["run_id"] == new)
    assert row["source_run_id"] == qc_chain["cluster"] and not row["input_complete"]


def test_mcp_limits_and_unregistered(cli_env, session):
    write_file(session.root, "1.数据质控/new.txt")
    assert not tools.get_file_impact(session.root, limit=101)["ok"]
    assert not tools.get_file_impact(session.root, section="unknown")["ok"]
    page = tools.get_file_impact(session.root, section="files")["data"]
    assert page["items"] == [{"status": "added", "path": "1.数据质控/new.txt", "direct_count": 0}]
    assert page["next_offset"] is None
