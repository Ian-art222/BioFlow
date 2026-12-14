import json

import pytest

from bioflow.services import discovery, plans, progress, warm_cache
from tests.conftest import write_file


def test_census_large_history_skips_protected_and_nested(session, monkeypatch, cli_env):
    root = session.root
    for name in (
        "old/工作 版本/1.R",
        "old/工作 版本/2.tsv",
        "old/nested/bioflow.yaml",
        "old/nested/no.py",
        "old/.tmp/skip.txt",
    ):
        write_file(root, name)
    (root / "old/link").symlink_to(root / "old/工作 版本", target_is_directory=True)
    monkeypatch.setattr(discovery, "MAX_ENTRIES", 2)
    monkeypatch.setattr(discovery, "_source_bytes", lambda *a: pytest.fail("read content"))
    info = discovery.census(session, modules=["old"])
    assert info["files"] == 2 and info["scripts"] == 1
    assert info["skipped"]["nested_project"] == 1
    result = cli_env("--json", "census", "-m", "old")
    assert json.loads(result.stdout)["data"] == info


def test_historic_heading_and_table():
    old = "\ufeff# 简报 #\r\n| 模块 | 内容 | 日期 |\r\n| --- | --- | --- |\r\n| 模块A | 旧 | 12 |\r\n# 记录 #\r\n## 模块A ##\r\n旧\r\n## 模块B\r\n保留\r\n"
    updated, info = progress._build_new_text(
        old,
        {"name": "模块A", "relpath": "A"},
        "| 模块A | 新 | 13 |",
        ["正文"],
        summary_title="简报",
        records_title="记录",
    )
    assert "旧" not in updated and "保留" in updated and info["body_updated"]
    assert updated.count("## 模块A") == 1 and updated.startswith("\ufeff")


def test_dependency_cache_matches_full(session, qc_chain, cli_env):
    warm_cache.warm(session)
    result = cli_env(
        "--json",
        "dependency",
        "revise",
        qc_chain["cluster"],
        "--remove",
        qc_chain["harmony"],
        "--add",
        qc_chain["qc"],
        "--reason",
        "revision",
        "--prepare",
    )
    plan = json.loads(result.stdout)["data"]
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    assert warm_cache.warm(session, incremental=True)["patched"]["graph"] == 1
    data = warm_cache.read(session, "graph")
    warm_cache.warm(session)
    assert data == warm_cache.read(session, "graph")


def test_imported_dependencies_patch_both_endpoints(session, cli_env):
    from tests.e2e.test_discovery import sample, scan

    sample(session.root)
    warm_cache.warm(session)
    plan = scan(cli_env, "-m", "A", "-m", "B", "--with-runs", "--prepare")
    plans.apply_plan(session, plan["id"], digest=plan["digest"])
    result = warm_cache.warm(session, incremental=True)
    assert result["patched"]["graph"] == 2
    graph = warm_cache.read(session, "graph")
    assert len(graph[1]) == 1
    warm_cache.warm(session)
    assert graph == warm_cache.read(session, "graph")


def test_incremental_acyclic_proof_only_for_safe_additions(session, qc_chain, monkeypatch):
    from bioflow.core import health
    from tests.conftest import make_node, make_run

    warm_cache.warm(session)
    make_run(session, make_node(session, "1.数据质控", "extra"), inputs=[qc_chain["qc"]])
    with monkeypatch.context() as patch:
        patch.setattr(
            health.nx,
            "strongly_connected_components",
            lambda *a: pytest.fail("unnecessary graph traversal"),
        )
        warm_cache.warm(session, incremental=True)
    partial = warm_cache.read(session, "issues")
    warm_cache.warm(session)
    assert partial == warm_cache.read(session, "issues")
    with session.write() as tx:
        session.repo.add_dependency(qc_chain["cluster"], qc_chain["qc"], "input")
        session.event(tx, "outside_edit")
    warm_cache.warm(session, incremental=True)
    assert any(r["code"] == "dependency_cycle" for r in warm_cache.read(session, "issues"))
    make_run(session, make_node(session, "1.数据质控", "standalone"))
    warm_cache.warm(session, incremental=True)
    assert any(r["code"] == "dependency_cycle" for r in warm_cache.read(session, "issues"))
