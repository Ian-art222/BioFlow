from bioflow.core.models import CheckpointSpec
from bioflow.mcp import tools
from bioflow.services import branches, checkpoints
from tests.conftest import write_file


def test_workspace_branch_context_and_documents(project_root, session, qc_chain, monkeypatch):
    write_file(project_root, "agent.md", "本项目规则")
    write_file(project_root, "Project_Progress.txt", "进度" * 800)
    write_file(project_root, "Database/Project_Parameters_example.txt", "example only")
    first = branches.create_branch(session, name="candidate", tips=[qc_chain["cluster"]])
    bid = first["branch"]["id"]
    assert not tools.create_branch(project_root, "candidate", [qc_chain["cluster"]])["ok"]
    monkeypatch.setattr(tools, "WRITES_ENABLED", False)
    assert tools.create_branch(project_root, "denied", [qc_chain["cluster"]])["error"]["code"] == "writes_disabled"
    revision = session.revision
    result = tools.open_project(project_root, module="2.细胞聚类", branch="candidate")
    assert result["ok"], result
    data = result["data"]
    assert data["documents"]["rules"]["text"] == "本项目规则"
    assert data["documents"]["parameters"]["status"] == "missing"
    assert "example only" not in str(data)
    cursor = data["documents"]["progress"]["next_offset"]
    page = tools.open_project(project_root, document="progress", offset=cursor)["data"]
    assert data["documents"]["progress"]["text"] + page["documents"]["progress"]["text"] == "进度" * 800
    assert data["branches"][0]["tips"] == [qc_chain["cluster"]]
    assert data["context"]["project_summary"]["branch"]["id"] == bid
    assert {r["run_id"] for r in data["context"]["current_runs"]} == {qc_chain["cluster"], qc_chain["harmony"]}
    assert data["resources"]["max_threads"] == 64
    assert len(data["layout"]) == 4
    assert session.revision == revision
    assert not (project_root / "Project_Parameters.txt").exists()


def test_workspace_rejects_unsafe_documents(project_root, session):
    (project_root / "agent.md").symlink_to(project_root.parent / "other")
    assert not tools.open_project(project_root)["ok"]
    assert not tools.open_project(project_root, document="../other")["ok"]


def test_resume_same_key_with_branch_scope(project_root, session, qc_chain):
    mid = session.repo.module_by_name("2.细胞聚类")["id"]
    for name in ("harmony", "cluster"):
        bid = branches.create_branch(session, name=name, tips=[qc_chain[name]])["branch"]["id"]
        checkpoints.save_checkpoint(session, CheckpointSpec.model_validate({
            "session_key": "shared", "module_id": mid, "branch_id": bid, "task": name,
            "run_ids": [qc_chain[name]],
        }))
    assert tools.resume_session(project_root, "shared")["data"]["task"] == "cluster"
    first = session.repo.branch_by_name("harmony")["id"]
    saved = tools.resume_session(project_root, "shared", module_id=mid, branch_id=first)["data"]
    assert saved["task"] == "harmony" and saved["branch"]["id"] == first
    assert saved["module_id"] == mid
    assert saved["runs"][0]["run_id"] == qc_chain["harmony"]
    other = session.repo.module_by_name("1.数据质控")["id"]
    assert not tools.resume_session(project_root, "shared", module_id=other, branch_id=first)["ok"]
    assert qc_chain["harmony"] in tools.compare_branches(project_root, ["harmony", "cluster"])["data"]["shared_run_ids"]


def test_rule_selection_and_pagination(project_root, session):
    def read(**kwargs):
        return tools.open_project(project_root, **kwargs)["data"]["documents"]["rules"]

    assert read() == {"path": "AGENTS.md", "status": "missing"}
    legacy = write_file(project_root, "agent.md", "历史" * 900)
    old = read()
    assert old["path"] == "agent.md"
    assert old["text"] + read(document="rules", offset=old["next_offset"])["text"] == legacy.read_text()
    primary = write_file(project_root, "AGENTS.md", "通用" * 900)
    first = read()
    assert first["path"] == "AGENTS.md"
    last = read(document="rules", offset=first["next_offset"])
    assert last["path"] == first["path"] and last["next_offset"] is None
    assert first["text"] + last["text"] == primary.read_text()
    primary.write_bytes(b"\xff")
    assert read()["status"] == "invalid_encoding"
    assert read()["path"] == "AGENTS.md"


def test_unsafe_primary_rules_do_not_fall_back(project_root, session):
    write_file(project_root, "agent.md", "legacy")
    (project_root / "AGENTS.md").symlink_to(project_root.parent / "outside")
    assert tools.open_project(project_root)["error"]["code"] == "safety_refused"


def test_branch_continuation_skips_documents_and_context(project_root, session, qc_chain, monkeypatch):
    from bioflow.services import workspace

    monkeypatch.setattr(workspace, "BRANCH_PAGE", 1)
    for name in ("a", "b", "c"):
        branches.create_branch(session, name=name, tips=[qc_chain["cluster"]])
    first = tools.open_project(project_root)["data"]
    assert first["branches"][0]["name"] == "a"

    def unexpected(*args, **kwargs):
        raise AssertionError("continuation must not reload the project")

    monkeypatch.setattr(workspace, "get_context", unexpected)
    monkeypatch.setattr(workspace, "_page", unexpected)
    second = tools.open_project(project_root, branch_offset=first["next_branch_offset"])["data"]
    assert set(second) == {"branches", "next_branch_offset"}
    assert second["branches"][0]["name"] == "b"
    third = tools.open_project(project_root, branch_offset=second["next_branch_offset"])["data"]
    assert third["branches"][0]["name"] == "c" and third["next_branch_offset"] is None
