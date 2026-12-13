"""Explicit, observation-only environment collection (FR-21).

BioFlow never executes an analysis script to find out what environment it used.
Collection runs a small, fixed set of *version queries* (``python --version``,
``Rscript -e sessionInfo()``) and stores the raw output as unconfirmed evidence.
Registered run environments remain immutable; observations live in their own
table and are linked to a run/module by ID.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
from typing import Any

from ..core.errors import UsageError
from ..core.ids import new_id, now_iso
from ..runtime import Session
from ..storage.repositories import Repository

MAX_OUTPUT = 20_000
PROBES = ("platform", "python", "r")


def _capture(argv: list[str], *, timeout: int = 15) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=dict(os.environ),
        )
    except FileNotFoundError:
        return {"status": "unavailable", "exit_code": None,
                "output": f"未找到可执行文件: {argv[0]}", "parsed": {}}
    except subprocess.TimeoutExpired:
        return {"status": "error", "exit_code": None,
                "output": f"探测超时（{timeout}s）", "parsed": {}}
    except OSError as exc:
        return {"status": "error", "exit_code": None, "output": str(exc), "parsed": {}}
    output = (proc.stdout + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")).strip()
    return {
        "status": "observed" if proc.returncode == 0 else "error",
        "exit_code": proc.returncode,
        "output": output[:MAX_OUTPUT],
        "parsed": {},
    }


def _probe_platform() -> tuple[list[str], dict[str, Any]]:
    return ["<builtin>"], {
        "status": "observed",
        "exit_code": 0,
        "output": platform.platform(),
        "parsed": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
    }


def _probe_python() -> tuple[list[str], dict[str, Any]]:
    argv = [sys.executable, "--version"]
    result = _capture(argv)
    match = re.search(r"(\d+\.\d+\.\d+)", result["output"])
    if match:
        result["parsed"] = {"version": match.group(1), "executable": sys.executable}
    return argv, result


def _probe_r() -> tuple[list[str], dict[str, Any]]:
    rscript = shutil.which("Rscript")
    if not rscript:
        return ["Rscript"], {
            "status": "unavailable",
            "exit_code": None,
            "output": "未找到 Rscript（R 未安装或不在 PATH）",
            "parsed": {},
        }
    argv = [rscript, "--vanilla", "-e", "sessionInfo()"]
    result = _capture(argv, timeout=30)
    match = re.search(r"R version (\d+\.\d+\.\d+)", result["output"])
    parsed: dict[str, Any] = {"executable": rscript}
    if match:
        parsed["version"] = match.group(1)
    attached = re.findall(r"^\s*\[\d+\]\s+(\S+)", result["output"], re.MULTILINE)
    if attached:
        parsed["session_packages"] = attached[:50]
    result["parsed"] = parsed
    return argv, result


def collect_environment(
    session: Session,
    *,
    run_id: str | None = None,
    module_id: str | None = None,
    probes: list[str] | None = None,
) -> dict[str, Any]:
    repo = session.repo
    if run_id:
        repo.run(run_id)
    if module_id:
        repo.module(module_id)
    if not run_id and not module_id:
        raise UsageError(
            "环境采集需要 --run <id> 或 --module <id>，避免把无关环境写成项目事实",
        )
    selected = probes or list(PROBES)
    unknown = [p for p in selected if p not in PROBES]
    if unknown:
        raise UsageError(
            f"未知探测项: {', '.join(unknown)}",
            details={"allowed": list(PROBES)},
        )

    captured: list[tuple[str, list[str], dict[str, Any]]] = []
    for probe in selected:
        if probe == "platform":
            argv, result = _probe_platform()
        elif probe == "python":
            argv, result = _probe_python()
        else:
            argv, result = _probe_r()
        captured.append((probe, argv, result))

    observations: list[dict[str, Any]] = []
    # one transaction: observations and their audit events are stored together,
    # without invalidating prepared plans once per probe.
    with session.write() as tx:
        repo = Repository(tx.conn)
        for probe, argv, result in captured:
            observation_id = new_id()
            repo.conn.execute(
                "INSERT INTO environment_observations(id, run_id, module_id, probe,"
                " command_json, status, exit_code, output, parsed_json, observed_at, confirmed)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                (
                    observation_id,
                    run_id,
                    module_id,
                    probe,
                    _json_list(argv),
                    result["status"],
                    result["exit_code"],
                    result["output"],
                    _json_obj(result["parsed"]),
                    now_iso(),
                ),
            )
            session.event(
                tx,
                "environment_observed",
                target_type="run" if run_id else "module",
                target_id=run_id or module_id,
                payload={
                    "probe": probe,
                    "status": result["status"],
                    "observation_id": observation_id,
                },
            )
            observations.append(
                {
                    "id": observation_id,
                    "probe": probe,
                    "command": argv,
                    "status": result["status"],
                    "exit_code": result["exit_code"],
                    "parsed": result["parsed"],
                    "output": result["output"][:1000],
                }
            )
    return {
        "run_id": run_id,
        "module_id": module_id,
        "observations": observations,
        "note": "环境观测是未确认证据，不修改已登记运行的 env；分析脚本从未被执行",
    }


def list_observations(
    session: Session, *, run_id: str | None = None, module_id: str | None = None
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if run_id:
        clauses.append("run_id = ?")
        params.append(run_id)
    if module_id:
        clauses.append("module_id = ?")
        params.append(module_id)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = session.db.connection.execute(
        f"SELECT * FROM environment_observations{where} ORDER BY observed_at DESC",
        tuple(params),
    ).fetchall()
    import json

    return {
        "observations": [
            {
                "id": row["id"],
                "run_id": row["run_id"],
                "module_id": row["module_id"],
                "probe": row["probe"],
                "command": json.loads(row["command_json"]),
                "status": row["status"],
                "exit_code": row["exit_code"],
                "output": row["output"],
                "parsed": json.loads(row["parsed_json"]),
                "observed_at": row["observed_at"],
                "confirmed": bool(row["confirmed"]),
            }
            for row in rows
        ],
        "note": "confirmed=false 表示这是观测证据，不是用户确认的正式环境",
    }


def _json_list(value: list[str]) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


def _json_obj(value: dict[str, Any]) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)
