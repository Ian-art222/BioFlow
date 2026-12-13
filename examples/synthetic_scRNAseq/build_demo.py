#!/usr/bin/env python3
"""End-to-end acceptance demo on synthetic data (no real research data).

Every step goes through the real ``bioflow`` CLI and reads the JSON envelope,
so the demo doubles as an executable walk-through of the PRD scenarios:

1. initialise an existing-style project without touching user files
2. register runs and build a dependency graph (QC -> Harmony/CCA/RPCA -> ...)
3. accept one exploratory branch and logically prune the others
4. archive and restore the pruned branch's output
5. invalidate a wrong upstream method and watch the cascade stop at independent data
6. register the corrected method as a new run version
7. update the formal progress document through preview -> plan -> apply

Usage::

    python build_demo.py                 # temporary project, removed afterwards
    python build_demo.py --out DIR       # keep the project in DIR (must be empty)
    python build_demo.py --bioflow PATH  # use a specific bioflow executable

The script refuses to run against a non-empty directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_SRC = HERE.parents[1] / "src"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Cli:
    def __init__(self, argv: list[str], project: Path) -> None:
        self.argv = argv
        self.project = project
        self.env = dict(os.environ, PYTHONIOENCODING="utf-8")
        if not (REPO_SRC / "bioflow").exists():
            return
        existing = self.env.get("PYTHONPATH")
        self.env["PYTHONPATH"] = f"{REPO_SRC}{os.pathsep}{existing}" if existing else str(REPO_SRC)

    def run(self, *args: str, check: bool = True, stdin: str | None = None) -> dict:
        proc = subprocess.run(
            [*self.argv, "--project", str(self.project), "--json", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=self.env,
            input=stdin,
        )
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = {"ok": False, "error": {"message": proc.stderr.strip()[-400:] or proc.stdout[-400:]}}
        if check and not payload.get("ok"):
            raise SystemExit(f"命令失败: bioflow {' '.join(args)}\n{json.dumps(payload, ensure_ascii=False, indent=2)}")
        return payload


def resolve_bioflow(explicit: str | None) -> list[str]:
    if explicit:
        return [explicit]
    found = shutil.which("bioflow")
    if found:
        return [found]
    return [sys.executable, "-m", "bioflow.cli.main"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", help="项目目录（必须为空；默认使用临时目录）")
    parser.add_argument("--bioflow", help="bioflow 可执行文件路径")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):  # keep our lines in order with subprocess output
        sys.stdout.reconfigure(line_buffering=True)

    temporary = args.out is None
    out = Path(args.out).resolve() if args.out else Path(tempfile.mkdtemp(prefix="bioflow_demo_"))
    if out.exists() and any(out.iterdir()):
        print(f"拒绝在非空目录中演示：{out}", file=sys.stderr)
        return 2
    specs = Path(tempfile.mkdtemp(prefix="bioflow_demo_specs_"))
    cli = Cli(resolve_bioflow(args.bioflow), out)
    started = time.perf_counter()

    def spec(name: str, payload: dict) -> str:
        path = specs / name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)

    def write(relpath: str, content: str) -> Path:
        path = out / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def register(node_key: str, method: str, inputs: list[dict], params: dict, script: str | None = None) -> str:
        return cli.run(
            "run", "register", "--node", nodes[node_key], "--spec",
            spec(f"run-{method}.json", {
                "method": method,
                "inputs": inputs,
                "script": {"path": script} if script else None,
                "parameters": params,
                "environment": {"R": "未记录", "note": "合成示例，未真实运行"},
                "input_complete": True,
            }),
        )["data"]["run"]["id"]

    def finish(run_id: str, outputs: list[str]) -> dict:
        for relpath in outputs:  # stand-ins for real analysis outputs
            write(relpath, f"synthetic output of run {run_id[:8]}\n")
        return cli.run(
            "run", "finish", run_id, "--spec",
            spec(f"finish-{run_id[:8]}.json", {
                "execution_status": "succeeded",
                "exit_code": 0,
                "outputs": [{"relpath": p} for p in outputs],
                "evidence": {"source": "synthetic-demo"},
            }),
        )["data"]

    def apply(plan: dict, *extra: str) -> dict:
        return cli.run("plan", "apply", plan["id"], "--digest", plan["digest"], *extra)["data"]

    # -- 1. initialise --------------------------------------------------- #
    print("1. 初始化项目（AGENTS.md、BioFlow、Bio-skill 和 Database）")
    raw = write("Database/RawData/counts.mtx", "%%MatrixMarket matrix coordinate integer general\n")
    write("1.数据质控/1.Script/01.Script-QC.R", "# 1. 读取数据\n# 2. 细胞过滤\n")
    (out / "2.细胞聚类").mkdir()
    raw_hash = sha256(raw)
    cli.run("init", "--workspace", "--name", "synthetic_scRNAseq", "--profile", "scRNA-seq")
    assert (out / "AGENTS.md").is_file() and not (out / "agent.md").exists()
    assert (out / "Bio-skill/bioflow-project/SKILL.md").is_file()
    assert sha256(raw) == raw_hash, "原始数据被改动"
    cli.run("module", "register", "1.数据质控")
    cli.run("module", "register", "2.细胞聚类")
    cli.run("module", "prepare", "2.细胞聚类")

    # -- 2. runs and graph ------------------------------------------------ #
    print("2. 登记运行并形成依赖图")
    nodes = {
        "qc": cli.run("node", "create", "--module", "1.数据质控", "--name", "QC", "--method-type", "Seurat")["data"]["node"]["id"],
        "harmony": cli.run("node", "create", "--module", "2.细胞聚类", "--name", "Harmony", "--method-type", "Harmony")["data"]["node"]["id"],
        "cca": cli.run("node", "create", "--module", "2.细胞聚类", "--name", "CCA", "--method-type", "CCA")["data"]["node"]["id"],
        "rpca": cli.run("node", "create", "--module", "2.细胞聚类", "--name", "RPCA", "--method-type", "RPCA")["data"]["node"]["id"],
        "cluster": cli.run("node", "create", "--module", "2.细胞聚类", "--name", "Cluster", "--method-type", "Louvain")["data"]["node"]["id"],
        "annotation": cli.run("node", "create", "--module", "2.细胞聚类", "--name", "Annotation", "--method-type", "manual")["data"]["node"]["id"],
        "deg": cli.run("node", "create", "--module", "2.细胞聚类", "--name", "DEG", "--method-type", "wilcox")["data"]["node"]["id"],
    }
    qc = register("qc", "Seurat", [{"relpath": "Database/RawData/counts.mtx", "role": "count_matrix"}],
                  {"min_cells": 3, "min_features": 200}, script="1.数据质控/1.Script/01.Script-QC.R")
    finish(qc, ["1.数据质控/4.Result/qc_v1.rds"])

    runs: dict[str, str] = {}
    for key, params in (("harmony", {"theta": 2}), ("cca", {"dims": 15}), ("rpca", {"sigma": 10})):
        runs[key] = register(key, key.upper(), [{"run_id": qc, "role": "qc_object"}], params)
        finish(runs[key], [f"2.细胞聚类/4.Result/{key}_v1.rds"])
        cli.run("branch", "create", "--name", key, "--tip", runs[key])
    runs["cluster"] = register("cluster", "Louvain", [{"run_id": runs["harmony"], "role": "integrated"}], {"resolution": 0.8})
    finish(runs["cluster"], ["2.细胞聚类/4.Result/cluster_v1.rds"])
    runs["annotation"] = register("annotation", "manual", [{"run_id": runs["cluster"], "role": "clusters"}], {})
    finish(runs["annotation"], ["2.细胞聚类/4.Result/annotation_v1.csv"])
    runs["deg"] = register("deg", "wilcox", [{"run_id": runs["cluster"], "role": "clusters"}], {"logfc_threshold": 0.5})
    finish(runs["deg"], ["2.细胞聚类/4.Result/deg_v1.csv"])

    status = cli.run("status")["data"]
    assert status["counts"]["valid_runs"] == 7, status["counts"]
    print("   7 个运行全部 valid；依赖图：")
    subprocess.run([*cli.argv, "--project", str(out), "graph"], env=cli.env, check=False)

    # -- 3. accept and prune ---------------------------------------------- #
    print("3. 接受 harmony 分支，并显式剪枝 cca / rpca（共享的 QC 保留）")
    cli.run("branch", "compare", "harmony", "cca", "rpca")
    cli.run("branch", "accept", "harmony")
    after_accept = cli.run("status")["data"]
    statuses = sorted(b["status"] for b in after_accept["branches"])
    assert statuses == ["accepted", "exploratory", "exploratory"], statuses
    prune = cli.run("branch", "prune", "cca", "rpca", "--prepare")["data"]
    assert prune["blocked"] is False
    result = apply(prune["plan"])
    assert result["files_deleted"] == 0 and qc in result["shared_runs_preserved"]
    assert (out / "2.细胞聚类/4.Result/cca_v1.rds").exists(), "逻辑剪枝不得删除文件"

    # -- 4. archive and restore ------------------------------------------- #
    print("4. 归档已剪枝分支的独占成果，再恢复（共享文件始终被阻止）")
    archive = cli.run("artifact", "archive", "--branch", "cca", "--prepare")["data"]
    assert archive["preview"]["blocked"], "共享的 QC 成果应被列为 blocked"
    moved = apply(archive["plan"])
    archived_id = moved["moved"][0]["artifact_id"]
    restore = cli.run("artifact", "restore", archived_id, "--prepare")["data"]["plan"]
    assert apply(restore)["restored"]

    # -- 4b. search index, environment observations ------------------------ #
    print("4b. 检索索引与环境观测（FTS5；固定探针，不执行分析脚本）")
    index_stats = cli.run("index", "stats")["data"]
    assert index_stats["fts_available"], index_stats
    assert cli.run("context", "--query", "Harmony")["data"]["current_runs"]
    cli.run("index", "rebuild")
    observations = cli.run("env", "collect", "--run", qc, "--probe", "platform")["data"]
    assert observations["observations"][0]["status"] == "observed"
    assert cli.run("env", "list", "--run", qc)["data"]["observations"]

    # -- 5. cascade invalidation ------------------------------------------- #
    print("5. 发现 QC 方法错误：先预览影响，再确认失效")
    preview = cli.run("run", "invalidate", qc, "--reason", "QC 方法不正确", "--dry-run")["data"]
    # QC v1 plus every transitive dependent: Harmony, CCA, RPCA, Cluster, Annotation, DEG
    assert len(preview["affected_runs"]) == 7, preview["affected_runs"]
    plan = cli.run("run", "invalidate", qc, "--reason", "QC 方法不正确", "--prepare")["data"]["plan"]
    apply(plan)
    status_after = cli.run("status")
    after = status_after["data"]
    assert after["counts"]["invalidated_runs"] == 7 and after["counts"]["valid_runs"] == 0, after["counts"]
    ctx = cli.run("context", "--query", "Cluster")["data"]
    assert ctx["current_runs"] == [], "失效结论不得出现在默认上下文中"
    assert any(w["code"] == "formal_documents_may_be_stale" for w in status_after["warnings"])
    assert sha256(raw) == raw_hash, "原始数据不得受失效影响"

    # -- 6. corrected method is a new version --------------------------------- #
    print("6. 修正方法登记为 QC v2（不覆写 v1）")
    qc_v2 = register("qc", "Seurat", [{"relpath": "Database/RawData/counts.mtx", "role": "count_matrix"}], {"min_cells": 5, "min_features": 300})
    finish(qc_v2, ["1.数据质控/4.Result/qc_v2.rds"])
    assert cli.run("run", "inspect", qc)["data"]["run"]["validity"] == "invalidated"
    assert cli.run("run", "inspect", qc_v2)["data"]["run"]["version"] == 2

    # -- 7. formal progress --------------------------------------------------- #
    print("7. 显式更新正式进度（预览差异 -> 计划 -> 应用）")
    cli.run("progress", "adopt-template")
    progress = cli.run(
        "progress", "preview", "--module", "1.数据质控",
        "--summary", "QC v2 已完成（min_cells=5）",
        "--line", "- 2026-12-11：QC v1 因方法错误失效；QC v2 采用 min_cells=5",
        "--prepare",
    )["data"]["plan"]
    apply(progress)
    text = (out / "Project_Progress.txt").read_text(encoding="utf-8")
    assert "QC v2 已完成" in text and "示例模块" in text, "只修改目标模块，保留其他内容"

    # -- 8. permanent purge (CLI plan + tombstone) ------------------------- #
    print("8. 永久回收：先归档，再用 CLI 计划确认（保留墓碑）")
    config = (out / "bioflow.yaml").read_text(encoding="utf-8")
    (out / "bioflow.yaml").write_text(
        config.replace("permanent_delete_enabled: false", "permanent_delete_enabled: true"),
        encoding="utf-8",
    )
    archive2 = cli.run("artifact", "archive", "--run", runs["cca"], "--prepare")["data"]
    assert apply(archive2["plan"])["moved"]
    artifact_id = next(
        i["artifact_id"] for i in archive2["items"] if i["relpath"].endswith("cca_v1.rds")
    )
    purge_preview = cli.run("gc", "--purge", artifact_id, "--dry-run")["data"]
    assert purge_preview["items"] and not purge_preview["blocked"], purge_preview
    purge_plan = cli.run("gc", "--purge", artifact_id, "--prepare")["data"]["plan"]
    purged = apply(purge_plan)
    assert purged["purged"], purged
    assert not (out / "2.细胞聚类/4.Result/cca_v1.rds").exists()
    listed = next(a for a in cli.run("artifact", "list")["data"] if a["id"] == artifact_id)
    assert listed["storage_status"] == "purged", listed

    # -- 9. diagnostics ------------------------------------------------------- #
    print("9. 诊断、恢复扫描与备份")
    doctor = cli.run("doctor")["data"]
    assert doctor["ok"], doctor["errors"]
    assert cli.run("recover")["data"]["safe_count"] == 0
    backup = specs / "state-backup.sqlite"
    cli.run("backup", "--to", str(backup))
    assert backup.exists()

    elapsed = time.perf_counter() - started
    print(f"\n全部场景通过，用时 {elapsed:.1f}s；原始数据哈希保持不变：{raw_hash[:16]}…")
    print(f"项目目录：{out}")
    if temporary:
        shutil.rmtree(out, ignore_errors=True)
        print("（临时项目已清理；使用 --out DIR 可保留）")
    shutil.rmtree(specs, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
