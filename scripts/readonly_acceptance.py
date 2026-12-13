#!/usr/bin/env python3
"""Read-only acceptance check for a real (or copied) BioFlow project.

The script never calls a mutating BioFlow command. It snapshots user files
(excluding ``.bioflow``), runs read-only queries, and verifies that every file
hash/metadata is unchanged afterwards. Use it on a read-only copy of a real
project for the V1.0 acceptance gate.

Exit codes: 0 all checks passed and no files changed; 1 a command failed or a
file changed; 2 usage error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

MAX_HASH_BYTES = 50 * 1024 * 1024
READ_ONLY_COMMANDS = [
    ("status", ["status"]),
    ("doctor", ["doctor"]),
    ("validate", ["validate"]),
    ("progress_inspect", ["progress", "inspect"]),
    ("index_stats", ["index", "stats"]),
    ("params", ["params", "list"]),
    ("context", ["context"]),
]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot(root: Path) -> dict[str, dict]:
    result: dict[str, dict] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == ".bioflow" or rel.startswith(".bioflow/") or rel == ".gitignore":
            continue
        stat = path.stat()
        if stat.st_size <= MAX_HASH_BYTES:
            result[rel] = {"size": stat.st_size, "sha256": _sha256(path)}
        else:  # never read GB-scale research data
            result[rel] = {
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "note": "large file: metadata only",
            }
    return result


def run(bioflow: list[str], project: Path, args: list[str]) -> dict:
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
    return {
        "ok": bool(payload.get("ok")),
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
    args = parser.parse_args()

    project = Path(args.project).expanduser()
    if not project.is_absolute() or not project.is_dir():
        print("--project 必须是存在的绝对路径", file=sys.stderr)
        return 2
    if not (project / "bioflow.yaml").is_file() or not (project / ".bioflow" / "state.sqlite").is_file():
        print("目标不是已初始化的 BioFlow 项目", file=sys.stderr)
        return 2

    bioflow = resolve_bioflow(args.bioflow)
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    before = snapshot(project)
    commands: dict[str, dict] = {}
    for label, command in READ_ONLY_COMMANDS:
        commands[label] = run(bioflow, project, command)
    after = snapshot(project)

    changed = sorted(set(before) ^ set(after))
    changed += sorted(
        rel for rel in before.keys() & after.keys() if before[rel] != after[rel]
    )
    failed = [name for name, info in commands.items() if not info["ok"]]
    report = {
        "project": str(project),
        "started_at": started,
        "commands": commands,
        "files_checked": len(before),
        "changed_files": changed,
        "read_only_verified": not changed,
        "failed_commands": failed,
        "ok": not changed and not failed,
        "note": "未执行 init/register/finish/invalidate/archive/gc/progress apply 等写命令",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
