"""Repository layer: the only place that knows SQL.

Services receive plain dicts; rows never leak outside this module. JSON columns
are serialised canonically and parsed on read so callers get Python objects.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ..core.errors import NotFoundError
from ..core.ids import dumps, loads, new_id, now_iso


def _run(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["params"] = loads(data.pop("params_json"))
    data["env"] = loads(data.pop("env_json"))
    data["evidence"] = loads(data.pop("evidence_json"))
    data["command"] = loads(data.pop("command_json"), None) if data.get("command_json") else None
    data.pop("command_json", None)
    data["input_complete"] = bool(data["input_complete"])
    return data


def _artifact(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["fingerprint"] = loads(data.pop("fingerprint_json"))
    data["protected"] = bool(data["protected"])
    return data


def _branch(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def _plan(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["request"] = loads(data.pop("request_json"))
    data["plan"] = loads(data.pop("plan_json"))
    return data


def _checkpoint(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["task"] = loads(data.pop("task_json"))
    return data


def _event(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["payload"] = loads(data.pop("payload_json"))
    return data


RUN_UPDATABLE = {
    "execution_status",
    "validation_status",
    "review_status",
    "validity",
    "invalidation_reason",
    "script_ref",
    "method",
    "params_json",
    "env_json",
    "command_json",
    "input_complete",
    "started_at",
    "ended_at",
    "evidence_json",
}

ARTIFACT_UPDATABLE = {
    "storage_status",
    "relpath",
    "fingerprint_json",
    "size_bytes",
    "protected",
    "ownership",
    "producing_run_id",
}

PLAN_UPDATABLE = {"status", "plan_json", "digest"}


class Repository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # -- helpers ------------------------------------------------------------
    def _one(self, sql: str, params: tuple[Any, ...]) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def _all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, params).fetchall())

    # -- meta / events ------------------------------------------------------
    def meta(self) -> dict[str, Any]:
        row = self._one("SELECT * FROM project_meta", ())
        if row is None:
            raise NotFoundError("项目元数据缺失")
        return dict(row)

    def revision(self) -> int:
        row = self._one("SELECT revision FROM project_meta", ())
        return int(row["revision"]) if row else 0

    def insert_event(
        self,
        *,
        revision: int,
        action: str,
        actor: str,
        interface: str,
        target_type: str | None = None,
        target_id: str | None = None,
        reason: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> str:
        event_id = new_id()
        self.conn.execute(
            "INSERT INTO events(id, revision, actor, interface, action, target_type, target_id,"
            " reason, payload_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                event_id,
                revision,
                actor,
                interface,
                action,
                target_type,
                target_id,
                reason,
                dumps(payload or {}),
                now_iso(),
            ),
        )
        return event_id

    def events(self, *, limit: int = 50, target_id: str | None = None) -> list[dict[str, Any]]:
        if target_id:
            rows = self._all(
                "SELECT * FROM events WHERE target_id = ? ORDER BY rowid DESC LIMIT ?",
                (target_id, limit),
            )
        else:
            rows = self._all("SELECT * FROM events ORDER BY rowid DESC LIMIT ?", (limit,))
        return [_event(r) for r in rows]

    # -- modules ------------------------------------------------------------
    def insert_module(
        self, *, name: str, relpath: str, profile: str | None = None, module_id: str | None = None
    ) -> str:
        module_id = module_id or new_id()
        self.conn.execute(
            "INSERT INTO modules(id, name, relpath, profile, created_at) VALUES (?,?,?,?,?)",
            (module_id, name, relpath, profile, now_iso()),
        )
        return module_id

    def module(self, module_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM modules WHERE id = ?", (module_id,))
        if row is None:
            raise NotFoundError("模块不存在", details={"module_id": module_id})
        return dict(row)

    def module_by_relpath(self, relpath: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM modules WHERE relpath = ?", (relpath,))
        return dict(row) if row else None

    def module_by_name(self, name: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM modules WHERE name = ?", (name,))
        return dict(row) if row else None

    def modules(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._all("SELECT * FROM modules ORDER BY relpath")]

    # -- nodes --------------------------------------------------------------
    def insert_node(
        self,
        *,
        module_id: str,
        logical_name: str,
        method_type: str | None = None,
        node_id: str | None = None,
    ) -> str:
        node_id = node_id or new_id()
        self.conn.execute(
            "INSERT INTO nodes(id, module_id, logical_name, method_type, created_at)"
            " VALUES (?,?,?,?,?)",
            (node_id, module_id, logical_name, method_type, now_iso()),
        )
        return node_id

    def node(self, node_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM nodes WHERE id = ?", (node_id,))
        if row is None:
            raise NotFoundError("节点不存在", details={"node_id": node_id})
        return dict(row)

    def node_by_name(self, module_id: str, logical_name: str) -> dict[str, Any] | None:
        row = self._one(
            "SELECT * FROM nodes WHERE module_id = ? AND logical_name = ?",
            (module_id, logical_name),
        )
        return dict(row) if row else None

    def nodes(self, module_id: str | None = None) -> list[dict[str, Any]]:
        if module_id:
            rows = self._all(
                "SELECT * FROM nodes WHERE module_id = ? ORDER BY created_at", (module_id,)
            )
        else:
            rows = self._all("SELECT * FROM nodes ORDER BY created_at")
        return [dict(r) for r in rows]

    # -- runs ---------------------------------------------------------------
    def insert_run(self, run: dict[str, Any]) -> str:
        run_id = run.get("id") or new_id()
        self.conn.execute(
            "INSERT INTO runs(id, node_id, version, execution_status, validation_status,"
            " review_status, validity, invalidation_reason, script_ref, method, params_json,"
            " env_json, command_json, input_complete, started_at, ended_at, evidence_json,"
            " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                run["node_id"],
                run["version"],
                run["execution_status"],
                run.get("validation_status", "unverified"),
                run.get("review_status", "exploratory"),
                run.get("validity", "unknown"),
                run.get("invalidation_reason"),
                run.get("script_ref"),
                run.get("method"),
                dumps(run.get("params", {})),
                dumps(run.get("env", {})),
                dumps(run["command"]) if run.get("command") else None,
                1 if run.get("input_complete", True) else 0,
                run.get("started_at"),
                run.get("ended_at"),
                dumps(run.get("evidence", {})),
                run.get("created_at") or now_iso(),
            ),
        )
        return run_id

    def run(self, run_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM runs WHERE id = ?", (run_id,))
        if row is None:
            raise NotFoundError("运行不存在", details={"run_id": run_id})
        return _run(row)

    def find_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM runs WHERE id = ?", (run_id,))
        return _run(row) if row else None

    def runs(self, *, node_id: str | None = None, ids: list[str] | None = None) -> list[dict[str, Any]]:
        if ids is not None:
            if not ids:
                return []
            placeholders = ",".join("?" * len(ids))
            rows = self._all(f"SELECT * FROM runs WHERE id IN ({placeholders})", tuple(ids))
        elif node_id:
            rows = self._all(
                "SELECT * FROM runs WHERE node_id = ? ORDER BY version", (node_id,)
            )
        else:
            rows = self._all("SELECT * FROM runs ORDER BY created_at")
        return [_run(r) for r in rows]

    def max_version(self, node_id: str) -> int:
        row = self._one("SELECT MAX(version) AS v FROM runs WHERE node_id = ?", (node_id,))
        return int(row["v"] or 0) if row else 0

    def update_run(self, run_id: str, **fields: Any) -> None:
        fields = dict(fields)
        for key in ("params", "env", "evidence"):
            if key in fields:
                fields[f"{key}_json"] = dumps(fields.pop(key))
        if "command" in fields:
            command = fields.pop("command")
            fields["command_json"] = dumps(command) if command is not None else None
        if "input_complete" in fields:
            fields["input_complete"] = 1 if fields["input_complete"] else 0
        unknown = set(fields) - RUN_UPDATABLE
        if unknown:
            raise ValueError(f"不可更新的 run 字段: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(
            f"UPDATE runs SET {assignments} WHERE id = ?", (*fields.values(), run_id)
        )

    # -- dependencies -------------------------------------------------------
    def add_dependency(self, parent_run_id: str, child_run_id: str, role: str = "input") -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO run_dependencies(parent_run_id, child_run_id, role)"
            " VALUES (?,?,?)",
            (parent_run_id, child_run_id, role),
        )

    def dependency_edges(self) -> list[tuple[str, str]]:
        rows = self._all("SELECT DISTINCT parent_run_id, child_run_id FROM run_dependencies")
        return [(r["parent_run_id"], r["child_run_id"]) for r in rows]

    def dependencies_of(self, run_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT d.*, p.version AS parent_version, n.logical_name AS parent_node,"
            " n.id AS parent_node_id FROM run_dependencies d"
            " JOIN runs p ON p.id = d.parent_run_id"
            " JOIN nodes n ON n.id = p.node_id"
            " WHERE d.child_run_id = ?",
            (run_id,),
        )
        return [dict(r) for r in rows]

    def dependents_of(self, run_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT d.*, c.version AS child_version, n.logical_name AS child_node"
            " FROM run_dependencies d JOIN runs c ON c.id = d.child_run_id"
            " JOIN nodes n ON n.id = c.node_id WHERE d.parent_run_id = ?",
            (run_id,),
        )
        return [dict(r) for r in rows]

    # -- artifacts ----------------------------------------------------------
    def insert_artifact(self, artifact: dict[str, Any]) -> str:
        artifact_id = artifact.get("id") or new_id()
        self.conn.execute(
            "INSERT INTO artifacts(id, producing_run_id, relpath, kind, ownership, protected,"
            " fingerprint_json, storage_status, size_bytes, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                artifact_id,
                artifact.get("producing_run_id"),
                artifact["relpath"],
                artifact["kind"],
                artifact.get("ownership", "owned"),
                1 if artifact.get("protected") else 0,
                dumps(artifact.get("fingerprint", {})),
                artifact.get("storage_status", "unknown"),
                artifact.get("size_bytes"),
                artifact.get("created_at") or now_iso(),
            ),
        )
        return artifact_id

    def artifact(self, artifact_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM artifacts WHERE id = ?", (artifact_id,))
        if row is None:
            raise NotFoundError("成果文件不存在", details={"artifact_id": artifact_id})
        return _artifact(row)

    def find_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM artifacts WHERE id = ?", (artifact_id,))
        return _artifact(row) if row else None

    def artifacts(
        self,
        *,
        producing_run_id: str | None = None,
        relpath: str | None = None,
        storage_status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if producing_run_id:
            clauses.append("producing_run_id = ?")
            params.append(producing_run_id)
        if relpath:
            clauses.append("relpath = ?")
            params.append(relpath)
        if storage_status:
            clauses.append("storage_status = ?")
            params.append(storage_status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._all(f"SELECT * FROM artifacts{where} ORDER BY created_at", tuple(params))
        return [_artifact(r) for r in rows]

    def update_artifact(self, artifact_id: str, **fields: Any) -> None:
        fields = dict(fields)
        if "fingerprint" in fields:
            fields["fingerprint_json"] = dumps(fields.pop("fingerprint"))
        if "protected" in fields:
            fields["protected"] = 1 if fields["protected"] else 0
        unknown = set(fields) - ARTIFACT_UPDATABLE
        if unknown:
            raise ValueError(f"不可更新的 artifact 字段: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(
            f"UPDATE artifacts SET {assignments} WHERE id = ?", (*fields.values(), artifact_id)
        )

    def add_ref(self, run_id: str, artifact_id: str, role: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO run_artifact_refs(run_id, artifact_id, role) VALUES (?,?,?)",
            (run_id, artifact_id, role),
        )

    def refs_of_run(self, run_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT r.role, a.* FROM run_artifact_refs r JOIN artifacts a ON a.id = r.artifact_id"
            " WHERE r.run_id = ? ORDER BY r.role",
            (run_id,),
        )
        result = []
        for row in rows:
            data = _artifact(row)
            data["ref_role"] = data.pop("role")
            result.append(data)
        return result

    def refs_for_artifact(self, artifact_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT * FROM run_artifact_refs WHERE artifact_id = ?", (artifact_id,)
        )
        return [dict(r) for r in rows]

    def artifact_reference_count(self, artifact_id: str) -> int:
        row = self._one(
            "SELECT COUNT(*) AS c FROM run_artifact_refs WHERE artifact_id = ?", (artifact_id,)
        )
        return int(row["c"]) if row else 0

    # -- branches -----------------------------------------------------------
    def insert_branch(
        self,
        *,
        name: str,
        module_id: str | None,
        status: str = "exploratory",
        branch_id: str | None = None,
    ) -> str:
        branch_id = branch_id or new_id()
        self.conn.execute(
            "INSERT INTO branches(id, module_id, name, status, created_at) VALUES (?,?,?,?,?)",
            (branch_id, module_id, name, status, now_iso()),
        )
        return branch_id

    def branch(self, branch_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM branches WHERE id = ?", (branch_id,))
        if row is None:
            raise NotFoundError("分支不存在", details={"branch_id": branch_id})
        return _branch(row)

    def branch_by_name(self, name: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM branches WHERE name = ?", (name,))
        return _branch(row) if row else None

    def branches(self, status: str | None = None) -> list[dict[str, Any]]:
        if status:
            rows = self._all("SELECT * FROM branches WHERE status = ? ORDER BY name", (status,))
        else:
            rows = self._all("SELECT * FROM branches ORDER BY name")
        return [_branch(r) for r in rows]

    def update_branch(self, branch_id: str, **fields: Any) -> None:
        allowed = {"status", "accepted_at", "module_id"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"不可更新的 branch 字段: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(
            f"UPDATE branches SET {assignments} WHERE id = ?", (*fields.values(), branch_id)
        )

    def add_tip(self, branch_id: str, run_id: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO branch_tips(branch_id, run_id) VALUES (?,?)",
            (branch_id, run_id),
        )

    def tips(self, branch_id: str) -> list[str]:
        rows = self._all("SELECT run_id FROM branch_tips WHERE branch_id = ?", (branch_id,))
        return [r["run_id"] for r in rows]

    def branches_with_tip(self, run_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT b.* FROM branches b JOIN branch_tips t ON t.branch_id = b.id"
            " WHERE t.run_id = ?",
            (run_id,),
        )
        return [_branch(r) for r in rows]

    # -- parameter events ----------------------------------------------------
    def insert_parameter_event(self, event: dict[str, Any]) -> str:
        event_id = event.get("id") or new_id()
        self.conn.execute(
            "INSERT INTO parameter_events(id, run_id, module_id, key, old_value_json,"
            " new_value_json, observed_at, evidence_json, confirmed) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                event_id,
                event.get("run_id"),
                event["module_id"],
                event["key"],
                dumps(event.get("old_value")) if event.get("old_value") is not None else None,
                dumps(event.get("new_value")) if event.get("new_value") is not None else None,
                event.get("observed_at") or now_iso(),
                dumps(event.get("evidence", {})),
                1 if event.get("confirmed") else 0,
            ),
        )
        return event_id

    def parameter_events(
        self, *, module_id: str | None = None, run_id: str | None = None
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
        if module_id:
            clauses.append("module_id = ?")
            params.append(module_id)
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._all(
            f"SELECT * FROM parameter_events{where} ORDER BY observed_at DESC", tuple(params)
        )
        result = []
        for row in rows:
            data = dict(row)
            data["old_value"] = loads(data.pop("old_value_json"), None) if data.get(
                "old_value_json"
            ) else None
            data.pop("old_value_json", None)
            data["new_value"] = loads(data.pop("new_value_json"), None) if data.get(
                "new_value_json"
            ) else None
            data.pop("new_value_json", None)
            data["evidence"] = loads(data.pop("evidence_json"))
            data["confirmed"] = bool(data["confirmed"])
            result.append(data)
        return result

    # -- external jobs -------------------------------------------------------
    def external_job(self, run_id: str, scheduler: str, job_id: str) -> dict[str, Any] | None:
        row = self._one(
            "SELECT * FROM external_jobs WHERE run_id = ? AND scheduler = ? AND job_id = ?",
            (run_id, scheduler, job_id),
        )
        return dict(row) if row is not None else None

    def external_jobs(
        self, *, run_id: str | None = None, scheduler: str | None = None,
        job_id: str | None = None, limit: int | None = None,
    ) -> list[dict[str, Any]]:
        filters = {
            key: value for key, value in (("run_id", run_id), ("scheduler", scheduler), ("job_id", job_id))
            if value is not None
        }
        where = " WHERE " + " AND ".join(f"{key} = ?" for key in filters) if filters else ""
        order = " ORDER BY observed_at DESC, run_id, scheduler, job_id"
        sql = f"SELECT * FROM external_jobs{where}{order}"
        params = tuple(filters.values())
        if limit is not None:
            sql += " LIMIT ?"
            params = (*params, limit)
        return [dict(row) for row in self._all(sql, params)]

    def upsert_external_job(self, job: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO external_jobs(run_id, scheduler, job_id, log_path, status, observed_at, recorded_at)"
            " VALUES (:run_id, :scheduler, :job_id, :log_path, :status, :observed_at, :recorded_at)"
            " ON CONFLICT(run_id, scheduler, job_id) DO UPDATE SET"
            " log_path = excluded.log_path, status = excluded.status,"
            " observed_at = excluded.observed_at, recorded_at = excluded.recorded_at",
            job,
        )

    # -- run requests --------------------------------------------------------
    def run_request(self, operation: str, key: str) -> dict[str, Any] | None:
        row = self._one(
            "SELECT request_digest, run_id, receipt_json FROM run_requests"
            " WHERE operation = ? AND request_key = ?",
            (operation, key),
        )
        if row is None:
            return None
        return {
            "digest": row["request_digest"],
            "run_id": row["run_id"],
            "receipt": loads(row["receipt_json"]),
        }

    def insert_run_request(
        self, operation: str, key: str, digest: str, run_id: str, receipt: dict[str, Any]
    ) -> None:
        self.conn.execute(
            "INSERT INTO run_requests(operation, request_key, request_digest, run_id, receipt_json)"
            " VALUES (?,?,?,?,?)",
            (operation, key, digest, run_id, dumps(receipt)),
        )

    # -- checkpoints ---------------------------------------------------------
    def insert_checkpoint(self, checkpoint: dict[str, Any]) -> str:
        checkpoint_id = checkpoint.get("id") or new_id()
        self.conn.execute(
            "INSERT INTO checkpoints(id, session_key, module_id, branch_id, task_json,"
            " created_at, supersedes_id) VALUES (?,?,?,?,?,?,?)",
            (
                checkpoint_id,
                checkpoint["session_key"],
                checkpoint.get("module_id"),
                checkpoint.get("branch_id"),
                dumps(checkpoint.get("task", {})),
                checkpoint.get("created_at") or now_iso(),
                checkpoint.get("supersedes_id"),
            ),
        )
        return checkpoint_id

    def checkpoint(self, checkpoint_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,))
        if row is None:
            raise NotFoundError("检查点不存在", details={"checkpoint_id": checkpoint_id})
        return _checkpoint(row)

    def latest_checkpoint(
        self, session_key: str | None = None, *,
        module_id: str | None = None, branch_id: str | None = None,
    ) -> dict[str, Any] | None:
        scope = {"session_key": session_key, "module_id": module_id, "branch_id": branch_id}
        filters = {column: value for column, value in scope.items() if value is not None}
        where = " WHERE " + " AND ".join(f"{column} = ?" for column in filters) if filters else ""
        row = self._one(
            f"SELECT * FROM checkpoints{where} ORDER BY created_at DESC, rowid DESC LIMIT 1",
            tuple(filters.values()),
        )
        return _checkpoint(row) if row else None

    # -- plans ---------------------------------------------------------------
    def insert_plan(self, plan: dict[str, Any]) -> str:
        plan_id = plan.get("id") or new_id()
        self.conn.execute(
            "INSERT INTO operation_plans(id, kind, base_revision, request_json, plan_json,"
            " digest, status, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                plan_id,
                plan["kind"],
                plan["base_revision"],
                dumps(plan.get("request", {})),
                dumps(plan.get("plan", {})),
                plan["digest"],
                plan.get("status", "prepared"),
                plan.get("created_at") or now_iso(),
                plan["expires_at"],
            ),
        )
        return plan_id

    def plan(self, plan_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM operation_plans WHERE id = ?", (plan_id,))
        if row is None:
            raise NotFoundError("操作计划不存在", details={"plan_id": plan_id})
        return _plan(row)

    def update_plan(self, plan_id: str, **fields: Any) -> None:
        unknown = set(fields) - PLAN_UPDATABLE
        if unknown:
            raise ValueError(f"不可更新的 plan 字段: {sorted(unknown)}")
        if "plan" in fields:
            fields["plan_json"] = dumps(fields.pop("plan"))
        if not fields:
            return
        assignments = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(
            f"UPDATE operation_plans SET {assignments} WHERE id = ?", (*fields.values(), plan_id)
        )

    def plans(self, *, status: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        clauses, params = [], []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._all(
            f"SELECT * FROM operation_plans{where} ORDER BY created_at DESC", tuple(params)
        )
        return [_plan(r) for r in rows]

    # -- plan tokens ---------------------------------------------------------
    def insert_token(self, token: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO plan_tokens(token, plan_id, scope, revision, digest, created_at,"
            " expires_at, consumed_at) VALUES (?,?,?,?,?,?,?,NULL)",
            (
                token["token"],
                token["plan_id"],
                token["scope"],
                token["revision"],
                token["digest"],
                token["created_at"],
                token["expires_at"],
            ),
        )

    def token(self, token: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM plan_tokens WHERE token = ?", (token,))
        return dict(row) if row else None

    def consume_token(self, token: str) -> None:
        self.conn.execute(
            "UPDATE plan_tokens SET consumed_at = ? WHERE token = ?", (now_iso(), token)
        )

    # -- file operations -----------------------------------------------------
    def insert_file_operation(self, op: dict[str, Any]) -> str:
        op_id = op.get("id") or new_id()
        self.conn.execute(
            "INSERT INTO file_operations(id, plan_id, artifact_id, old_relpath, archive_relpath,"
            " expected_fingerprint_json, phase, error, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                op_id,
                op["plan_id"],
                op.get("artifact_id"),
                op["old_relpath"],
                op["archive_relpath"],
                dumps(op.get("expected_fingerprint", {})),
                op.get("phase", "pending"),
                op.get("error"),
                now_iso(),
            ),
        )
        return op_id

    def update_file_operation(self, op_id: str, **fields: Any) -> None:
        allowed = {"phase", "error", "archive_relpath", "old_relpath"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"不可更新的 file_operation 字段: {sorted(unknown)}")
        fields["updated_at"] = now_iso()
        assignments = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(
            f"UPDATE file_operations SET {assignments} WHERE id = ?", (*fields.values(), op_id)
        )

    def file_operations(self, plan_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT * FROM file_operations WHERE plan_id = ? ORDER BY rowid", (plan_id,)
        )
        result = []
        for row in rows:
            data = dict(row)
            data["expected_fingerprint"] = loads(data.pop("expected_fingerprint_json"))
            result.append(data)
        return result

    # -- document exports ----------------------------------------------------
    def insert_document_export(self, export: dict[str, Any]) -> str:
        export_id = export.get("id") or new_id()
        self.conn.execute(
            "INSERT INTO document_exports(id, kind, relpath, source_revision, sha256, timestamp)"
            " VALUES (?,?,?,?,?,?)",
            (
                export_id,
                export["kind"],
                export["relpath"],
                export["source_revision"],
                export["sha256"],
                export.get("timestamp") or now_iso(),
            ),
        )
        return export_id

    def latest_document_export(self, kind: str, relpath: str) -> dict[str, Any] | None:
        row = self._one(
            "SELECT * FROM document_exports WHERE kind = ? AND relpath = ?"
            " ORDER BY rowid DESC LIMIT 1",
            (kind, relpath),
        )
        return dict(row) if row else None

    # -- context docs (search index) ----------------------------------------
    def upsert_context_doc(self, doc: dict[str, Any]) -> str:
        existing = self._one(
            "SELECT id FROM context_docs WHERE source_type = ? AND source_id = ?",
            (doc["source_type"], doc.get("source_id")),
        )
        if existing:
            self.conn.execute(
                "UPDATE context_docs SET content = ?, source_relpath = ?, source_fingerprint = ?,"
                " updated_at = ? WHERE id = ?",
                (
                    doc["content"],
                    doc.get("source_relpath"),
                    doc.get("source_fingerprint"),
                    now_iso(),
                    existing["id"],
                ),
            )
            return existing["id"]
        doc_id = new_id()
        self.conn.execute(
            "INSERT INTO context_docs(id, source_type, source_id, source_relpath,"
            " source_fingerprint, content, updated_at) VALUES (?,?,?,?,?,?,?)",
            (
                doc_id,
                doc["source_type"],
                doc.get("source_id"),
                doc.get("source_relpath"),
                doc.get("source_fingerprint"),
                doc["content"],
                now_iso(),
            ),
        )
        return doc_id
