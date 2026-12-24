import json
import re
import subprocess
import sys

from typer.testing import CliRunner

from bioflow.cli.main import app
from bioflow.mcp import tools
from bioflow.runtime import Session


def initialize(root, *args):
    return CliRunner().invoke(app, ["--project", str(root), "--json", "init", "--workspace", *args])


def test_portable_project_layout(tmp_path):
    root = tmp_path / "项目 A"
    dry = initialize(root, "--dry-run")
    assert dry.exit_code == 0 and not root.exists()
    preview = json.loads(dry.stdout)["data"]
    assert not preview["blocked"]
    paths = {item["path"] for item in preview["actions"]}
    assert "AGENTS.md" in paths and "agent.md" not in paths
    second = tmp_path / "B"
    for project in (root, second):
        result = initialize(project)
        assert result.exit_code == 0, result.output
        assert not (project / "agent.md").exists()
        rules = (project / "AGENTS.md").read_text()
        figures = (project / "Bio-skill/bioflow-figures/SKILL.md").read_text()
        for guide in (rules, figures):
            assert "PNG 预览图" in guide and "![" in guide
            assert "PDF、SVG" in guide and "绝对路径" in guide
        assert "Word、Excel、PPT 和 PDF" in rules and "最终回复" in rules
        links = re.findall(r"\]\((Bio-skill/[^)]+/SKILL.md)\)", rules)
        assert len(set(links)) == 7
        assert all((project / link).is_file() for link in links)
        assert "agent.md" not in rules
        assert "{root}" not in rules
        assert len(list((project / "Bio-skill").glob("*/SKILL.md"))) == 7
        assert (project / "Database/RawData").is_dir()
        assert not (project / "Project_Progress.txt").exists()
        assert not (project / "Project_Parameters.txt").exists()
        with Session.open(project=project) as s:
            assert not s.repo.modules()
            assert all(s.is_protected(d) for d in ("Database", "BioFlow", "Bio-skill"))
    with Session.open(project=second) as s:
        second_id = s.project_id
    moved = root.rename(tmp_path / "新地址")
    reply = subprocess.check_output(
        [sys.executable, str(moved / "BioFlow"), "--json", "status"],
        cwd=second,
        text=True,
    )
    with Session.open(project=moved) as s:
        assert s.project_id != second_id
        assert json.loads(reply)["project_id"] == s.project_id
    rules_page = tools.open_project(moved)["data"]["documents"]["rules"]
    assert rules_page["path"] == "AGENTS.md"
    assert rules_page["text"] == (moved / "AGENTS.md").read_text()
    assert rules_page["next_offset"] is None


def test_existing_layout_preserves_edits(project_root, session, qc_chain):
    (project_root / "agent.md").write_text("已有约束")
    (project_root / "AGENTS.md").write_text("已有指引")
    raw = project_root / "Database/RawData/raw_counts.mtx"
    assert initialize(project_root).exit_code == 0
    path = project_root / "Bio-skill/bioflow-analysis/SKILL.md"
    path.write_text("项目自定义")
    revision = session.revision
    assert initialize(project_root).exit_code == 0
    assert session.revision == revision
    assert path.read_text() == "项目自定义"
    assert (project_root / "agent.md").read_text() == "已有约束"
    assert (project_root / "AGENTS.md").read_text() == "已有指引"
    assert raw.read_text() == "raw"
    assert session.repo.run(qc_chain["qc"])["validity"] == "valid"


def test_layout_refuses_conflicts_before_initializing(tmp_path):
    root = tmp_path / "A"
    root.mkdir()
    (root / "Bio-skill").symlink_to(tmp_path)
    assert initialize(root).exit_code != 0
    assert not (root / ".bioflow").exists()
    assert not (tmp_path / "bioflow-project").exists()
    other = tmp_path / "B"
    other.mkdir()
    (other / "Database").write_text("existing")
    assert initialize(other).exit_code != 0
    assert not (other / "bioflow.yaml").exists()


def test_local_reinit_and_code_conflict(tmp_path):
    root = tmp_path / "project"
    assert initialize(root).exit_code == 0
    cmd = [sys.executable, str(root / "BioFlow"), "--json", "init", "--workspace"]
    data = json.loads(subprocess.check_output(cmd, cwd=tmp_path, text=True))
    assert data["project_id"] and data["data"]["created_paths"] == []
    program = root / "BioFlow/bioflow/runtime.py"
    program.write_text("local version")
    assert json.loads(initialize(root, "--dry-run").stdout)["data"]["blocked"]
    assert initialize(root).exit_code != 0
    assert program.read_text() == "local version"


def test_workspace_branch_isolation(tmp_path):
    from bioflow.services.modules import register_module
    from tests.conftest import make_node, make_run

    left, right = tmp_path / "one", tmp_path / "two"
    for root in (left, right):
        assert initialize(root).exit_code == 0
        (root / "1.分析").mkdir()
        with Session.open(project=root) as s:
            register_module(s, path="1.分析")
            node = make_node(s, "1.分析", "Synthetic")
            run = make_run(s, node, outputs=["1.分析/4.Result/data.txt"])
            from bioflow.services import branches

            assert not tools.create_branch(root, root.name, [run])["ok"]
            branches.create_branch(s, name=root.name, tips=[run])
    for root in (left, right):
        assert [b["name"] for b in tools.open_project(root)["data"]["branches"]] == [root.name]


def test_local_mcp_from_another_directory(tmp_path):
    import asyncio

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    root = tmp_path / "workspace"
    assert initialize(root).exit_code == 0
    (root / "agent.md").write_text("legacy rules")
    (root / "AGENTS.md").write_text("local project rules")

    async def check():
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(root / "BioFlow"), "mcp"],
            cwd=tmp_path,
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            reply = await client.call_tool("open_project", {})
            assert (
                reply.structured_content["data"]["documents"]["rules"]["text"]
                == "local project rules"
            )

    asyncio.run(check())


def test_workspace_keeps_existing_checkout_separate(tmp_path):
    checkout = tmp_path / "BioFlow"
    checkout.mkdir()
    (checkout / "README.md").write_text("existing checkout")
    assert json.loads(initialize(tmp_path, "--dry-run").stdout)["data"]["blocked"]
    assert initialize(tmp_path).exit_code != 0
    assert not (checkout / "__main__.py").exists()


def test_workspace_does_not_mask_legacy_rules(tmp_path):
    (tmp_path / "agent.md").write_text("项目特有的规则")
    dry = json.loads(initialize(tmp_path, "--dry-run").stdout)["data"]
    assert "agent.md" in dry["preserved"]
    assert all(item["path"] != "AGENTS.md" for item in dry["actions"])
    assert initialize(tmp_path).exit_code == 0
    assert not (tmp_path / "AGENTS.md").exists()
    assert tools.open_project(tmp_path)["data"]["documents"]["rules"]["text"] == "项目特有的规则"


def test_workspace_codex_skills(tmp_path):
    root = tmp_path / "scoped"
    links = root / ".agents/skills"
    plan = json.loads(initialize(root, "--dry-run").stdout)["data"]
    assert len([a for a in plan["actions"] if a["action"] == "symlink"]) == 7
    assert not root.exists()
    (links / "custom").mkdir(parents=True)
    assert initialize(root).exit_code == 0
    assert (links / "custom").is_dir()
    for skill in (root / "Bio-skill").glob("bioflow-*"):
        link = links / skill.name
        assert link.is_symlink() and not link.readlink().is_absolute()
        assert link.samefile(skill)
    moved = root.rename(tmp_path / "moved")
    assert (moved / ".agents/skills/bioflow-project/SKILL.md").is_file()
    assert not json.loads(initialize(moved).stdout)["data"]["created_paths"]


def test_workspace_skill_mount_conflict(tmp_path):
    root = tmp_path / "conflict"
    target = root / ".agents/skills/bioflow-analysis"
    target.mkdir(parents=True)
    assert initialize(root).exit_code != 0
    assert not (root / "bioflow.yaml").exists()
    assert target.is_dir() and not target.is_symlink()


def test_plain_init_has_no_skill_mount(tmp_path):
    root = tmp_path / "ordinary"
    result = CliRunner().invoke(app, ["--project", str(root), "init"])
    assert result.exit_code == 0
    assert not (root / ".agents").exists()


def test_mounts_for_prior_intact_workspace(tmp_path, monkeypatch):
    from hashlib import sha256

    from bioflow.services import scaffold

    root = tmp_path / "prior"
    assets = scaffold._assets
    rel = "BioFlow/bioflow/services/scaffold.py"
    previous = b"# previous release\n"
    with monkeypatch.context() as patch:
        patch.setattr(scaffold, "_assets", lambda: {**assets(), rel: previous})
        assert initialize(root).exit_code == 0
    link = root / ".agents/skills/bioflow-analysis"
    link.unlink()
    monkeypatch.setattr(scaffold, "PRIOR_SCAFFOLD", sha256(previous).hexdigest(), raising=False)
    assert initialize(root).exit_code == 0
    assert link.is_symlink() and (root / rel).read_bytes() == previous
    (root / rel).write_bytes(b"# unknown\n")
    assert initialize(root).exit_code != 0
