#!/usr/bin/env python3
"""Read-only acceptance check for a real (or copied) BioFlow project.

The script never calls a mutating BioFlow command. It compares filesystem metadata before and after read-only queries, including the state database. Use it on a read-only copy of a real
project for the V1.0 acceptance gate.

Exit codes: 0 all checks passed and no files changed; 1 a command failed or a
file changed; 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

READ_ONLY_COMMANDS = [
    ("status", ["status"]),
    ("doctor", ["doctor"]),
    ("validate", ["validate"]),
    ("progress_inspect", ["progress", "inspect"]),
    ("index_stats", ["index", "stats"]),
    ("params", ["params", "list"]),
    ("context", ["context"]),
]


EXTENDED_COMMANDS = [
    ("params_inspect", ["params", "inspect"]),
    ("census", ["census"]),
    ("scan_changes", ["scan", "--changes"]),
]


def _metadata(meta):
    return (
        meta.st_dev,
        meta.st_ino,
        meta.st_mode,
        meta.st_size,
        meta.st_mtime_ns,
        meta.st_ctime_ns,
    )


def snapshot(root: Path) -> dict[str, tuple]:
    """Compare metadata only, including links and state. Fail on unreadable paths."""
    result = {".": _metadata(root.lstat())}

    def visit(folder):
        with os.scandir(folder) as entries:
            for entry in entries:
                meta = entry.stat(follow_symlinks=False)
                result[os.path.relpath(entry.path, root)] = _metadata(meta)
                if entry.is_dir(follow_symlinks=False):
                    visit(entry.path)

    visit(root)
    return result


def run(bioflow: list[str], project: Path, args: list[str]) -> dict:
    started = time.monotonic()
    proc = subprocess.run(
        [*bioflow, "--project", str(project), "--json", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
    )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        payload = {
            "ok": False,
            "error": {"message": (proc.stderr or proc.stdout).strip()[-800:]},
        }
    data = payload.get("data") or {}
    details = {
        key: data[key]
        for key in (
            "ok",
            "summary",
            "supported",
            "exists",
            "template_ready",
            "format",
            "editable",
            "files",
            "counts",
        )
        if isinstance(data, dict) and key in data
    }
    if isinstance(data, dict):
        if "checks" in data and args == ["validate"]:
            details["failures"] = dict(
                Counter(c["check_id"] for c in data["checks"] if c["status"] == "fail")
            )
        if "module_blocks" in data:
            details["blocks"] = len(data["module_blocks"])
        if args == ["params", "inspect"]:
            details["coverage"] = dict(Counter(m["status"] for m in data.get("modules", [])))
    return {
        "elapsed_s": round(time.monotonic() - started, 4),
        "ok": bool(payload.get("ok"))
        and proc.returncode == 0
        and details.get("ok", True)
        and not details.get("summary", {}).get("fail"),
        "details": details,
        "exit_code": proc.returncode,
        "revision": payload.get("revision"),
        "error": payload.get("error"),
        "warnings": payload.get("warnings", []),
    }


def resolve_bioflow(explicit: str | None) -> list[str]:
    if explicit:
        return [explicit]
    found = shutil.which("bioflow")
    if found:
        return [found]
    return [sys.executable, "-m", "bioflow.cli.main"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="已初始化项目根目录（绝对路径）")
    parser.add_argument("--bioflow", help="bioflow 可执行文件；默认从 PATH 查找")
    parser.add_argument("--out", help="可选：把 JSON 报告写入该路径")
    parser.add_argument(
        "--extended",
        action="store_true",
        help="附加参数模板、目录统计和增量扫描，要求两份文档均可识别",
    )
    args = parser.parse_args()

    project = Path(args.project).expanduser()
    if not project.is_absolute() or not project.is_dir():
        print("--project 必须是存在的绝对路径", file=sys.stderr)
        return 2
    if (
        not (project / "bioflow.yaml").is_file()
        or not (project / ".bioflow" / "state.sqlite").is_file()
    ):
        print("目标不是已初始化的 BioFlow 项目", file=sys.stderr)
        return 2

    project = project.resolve()
    if any(
        p.is_symlink()
        for p in (project / "bioflow.yaml", project / ".bioflow", project / ".bioflow/state.sqlite")
    ):
        parser.error("项目配置与状态路径不能是符号链接")
    if args.out:
        dest = Path(args.out).expanduser()
        if dest.resolve().is_relative_to(project) or os.path.lexists(dest):
            parser.error("报告必须写入项目外的新文件")
    bioflow = resolve_bioflow(args.bioflow)
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    before = snapshot(project)
    commands: dict[str, dict] = {}
    for label, command in READ_ONLY_COMMANDS + (EXTENDED_COMMANDS if args.extended else []):
        info = run(bioflow, project, command)
        if (
            args.extended
            and label in {"progress_inspect", "params_inspect"}
            and not info["details"].get("supported")
        ):
            info["ok"] = False
        commands[label] = info
    after = snapshot(project)

    changed = sorted(set(before) ^ set(after))
    changed += sorted(rel for rel in before.keys() & after.keys() if before[rel] != after[rel])
    failed = [name for name, info in commands.items() if not info["ok"]]
    report = {
        "project": str(project),
        "started_at": started,
        "commands": commands,
        "files_checked": len(before),
        "changes": len(changed),
        "changed_files": changed,
        "read_only_verified": not changed,
        "failed_commands": failed,
        "ok": not changed and not failed,
        "note": "未执行 init/register/finish/invalidate/archive/gc/progress apply 等写命令",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.out:
        with dest.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
