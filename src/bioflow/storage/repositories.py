"""Repository layer: the only place that knows SQL.

Services receive plain dicts; rows never leak outside this module. JSON columns
are serialised canonically and parsed on read so callers get Python objects.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Any

from ..core.errors import NotFoundError
from ..core.ids import dumps, loads, new_id, now_iso


def _id_batches(ids: set[str]) -> Iterator[tuple[str, tuple[str, ...]]]:
    """Keep IN clauses below SQLite's traditional 999-variable limit."""
    ordered = sorted(ids)
    for start in range(0, len(ordered), 500):
        batch = tuple(ordered[start : start + 500])
        yield ",".join("?" * len(batch)), batch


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


def _checkpoint(row: sqlite3.Row, *, include_context: bool = False) -> dict[str, Any]:
    data = dict(row)
    data["task"] = loads(data.pop("task_json"))
    if not include_context:
        data["task"].pop("_context_marks", None)
        data["task"].pop("_memory_marks", None)
        data["task"].pop("_rollup",None)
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

    def latest_archives(self):
        return {row["artifact_id"]: dict(row) for row in self._all(
            "SELECT artifact_id, plan_id, updated_at, rowid FROM file_operations "
            "WHERE phase='moved' ORDER BY rowid"
        )}

    def version_events(self):
        return [_event(row) for row in self._all(
            "SELECT * FROM events WHERE target_type='result_version' "
            "AND action IN ('version_added','version_selected') ORDER BY rowid"
        )]

    def event_page(self, cursor):
        """Resume by row id and event identity, even after a server restart."""
        seq, _, identity = (cursor or "").partition("_")
        if not cursor:
            return self.event_tail(limit=10)[::-1], False, True
        valid = seq.isdecimal() and len(seq) <= 18 and self.conn.execute(
            "SELECT 1 FROM events WHERE rowid=? AND id=?", (int(seq), identity)
        ).fetchone() is not None
        rows = self._all("SELECT rowid AS seq,id,revision,action,created_at FROM events "
                         "WHERE rowid>? ORDER BY rowid LIMIT 257", (int(seq) if valid else 0,))
        return [dict(r) for r in rows[:256]], len(rows) > 256, not valid

    def event_tail(self, *, limit: int = 65) -> list[dict]:
        """Committed event order, without actors, paths or arbitrary payloads."""
        return [
            dict(row)
            for row in self._all(
                "SELECT rowid AS seq, id, revision, action, created_at"
                " FROM events ORDER BY rowid DESC LIMIT ?",
                (limit,),
            )
        ]

    def events(self, *, limit: int = 50, target_id: str | None = None) -> list[dict[str, Any]]:
        if target_id:
            rows = self._all(
                "SELECT * FROM events WHERE target_id = ? ORDER BY rowid DESC LIMIT ?",
                (target_id, limit),
            )
        else:
            rows = self._all("SELECT * FROM events ORDER BY rowid DESC LIMIT ?", (limit,))
        return [_event(r) for r in rows]

    # -- project status (omit potentially large JSON payloads) --------------
    def module_counts(self) -> dict[str, dict[str, int]]:
        rows = self._all(
            "SELECT n.module_id, COUNT(DISTINCT n.id) AS nodes, COUNT(r.id) AS runs,"
            " COUNT(CASE WHEN r.validity = 'valid' THEN 1 END) AS valid_runs,"
            " COUNT(CASE WHEN r.validity = 'invalidated' THEN 1 END) AS invalidated_runs,"
            " COUNT(CASE WHEN r.validity = 'unknown' THEN 1 END) AS unverified_runs"
            " FROM nodes n LEFT JOIN runs r ON r.node_id = n.id GROUP BY n.module_id"
        )
        counts = {}
        for row in rows:
            values = dict(row)
            module_id = values.pop("module_id")
            counts[module_id] = values
        return counts

    def artifact_storage_counts(self) -> dict[str, int]:
        rows = self._all(
            "SELECT storage_status, COUNT(*) AS total FROM artifacts GROUP BY storage_status"
        )
        return {row["storage_status"]: row["total"] for row in rows}

    def branch_tip_states(self) -> dict[str, list[dict[str, Any]]]:
        rows = self._all(
            "SELECT t.branch_id, t.run_id, r.execution_status, r.validity FROM branch_tips t"
            " LEFT JOIN runs r ON r.id = t.run_id ORDER BY t.branch_id, t.run_id"
        )
        tips: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            tips.setdefault(row["branch_id"], []).append(dict(row))
        return tips

    def prepared_plan_ids(self) -> list[str]:
        rows = self._all(
            "SELECT id FROM operation_plans WHERE status = 'prepared' ORDER BY created_at DESC"
        )
        return [row["id"] for row in rows]

    def progress_changes(self, relpath: str) -> dict[str, int]:
        """Latest invalidation per module since its last explicit body edit."""
        rows = self.conn.execute(
            "SELECT revision, action, target_id, payload_json FROM events"
            " WHERE action IN ('cascade_invalidate', 'formal_progress_updated')"
            " ORDER BY rowid DESC"
        )
        updated: dict[str, int] = {}
        affected: dict[str, int] = {}
        for row in rows:
            payload = loads(row["payload_json"])
            if row["action"] == "formal_progress_updated":
                if payload.get("document") == relpath and payload.get("body_updated"):
                    updated.setdefault(row["target_id"], row["revision"])
                continue
            for rid in payload.get("affected") or [row["target_id"]]:
                if rid:
                    affected.setdefault(rid, row["revision"])
        pending: dict[str, int] = {}
        for placeholders, batch in _id_batches(set(affected)):
            runs = self._all(
                "SELECT r.id, n.module_id FROM runs r JOIN nodes n ON n.id = r.node_id"
                f" WHERE r.id IN ({placeholders})", batch,
            )
            for run in runs:
                mid, rev = run["module_id"], affected[run["id"]]
                if rev > updated.get(mid, -1):
                    pending[mid] = max(pending.get(mid, -1), rev)
        return pending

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
    def registered_script_paths(self) -> set[str]:
        return {r[0] for r in self._all("SELECT DISTINCT script_ref FROM runs WHERE script_ref IS NOT NULL")}

    def inventory_baseline(self) -> dict[str, dict[str, Any]]:
        """Use the most recent registration per path, never an older active version."""
        rows = self._all(
            "SELECT relpath, kind, storage_status, protected, fingerprint_json FROM artifacts "
            "WHERE rowid IN (SELECT max(rowid) FROM artifacts GROUP BY relpath)"
        )
        return {
            r["relpath"]: {
                "kind": r["kind"],
                "status": r["storage_status"],
                "protected": bool(r["protected"]),
                "fingerprint": loads(r["fingerprint_json"], {}),
            }
            for r in rows
        }

    def inventory_updates(self, ids: set[str]) -> dict | None:
        updates = {}
        for placeholders, batch in _id_batches(ids):
            rows = self._all(
                "SELECT a.relpath, a.kind, a.storage_status, a.protected, a.fingerprint_json FROM artifacts t "
                "JOIN artifacts a ON a.rowid=(SELECT max(rowid) FROM artifacts WHERE relpath=t.relpath) "
                f"WHERE t.id IN ({placeholders})", batch,
            )
            if len(rows) != len(batch):
                return None
            for row in rows:
                updates[row["relpath"]] = {
                    "kind": row["kind"], "status": row["storage_status"],
                    "protected": bool(row["protected"]),
                    "fingerprint": loads(row["fingerprint_json"], {}),
                }
        return updates

    def registered_artifact_paths(self) -> set[str]:
        return {r[0] for r in self._all("SELECT DISTINCT relpath FROM artifacts")}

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

    def context_artifact_runs(self, ids: set[str]) -> set[str]:
        result = set()
        for placeholders, batch in _id_batches(ids):
            for row in self._all(
                "SELECT a.producing_run_id, x.run_id FROM artifacts a"
                " LEFT JOIN run_artifact_refs x ON x.artifact_id=a.id"
                f" WHERE a.id IN ({placeholders})",
                batch,
            ):
                result.update(rid for rid in row if rid)
        return result

    def context_candidates(
        self,
        module_id: str | None,
        branch_id: str | None,
        *,
        search: bool,
        labels: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Stream live state in stable ranking tie order, without materializing the graph."""
        params = []
        prefix = ""
        scope = ""
        if branch_id:
            # Apply module filtering after traversal so cross-module ancestry survives.
            prefix = (
                "WITH RECURSIVE scope(id) AS ("
                " SELECT run_id FROM branch_tips WHERE branch_id=?"
                " UNION SELECT d.parent_run_id FROM scope s"
                " JOIN run_dependencies d ON d.child_run_id=s.id) "
            )
            params.append(branch_id)
            scope = " JOIN scope s ON s.id=r.id"
        columns = (
            "r.id, n.module_id, r.input_complete, r.execution_status, r.validity,"
            " r.review_status, r.evidence_json"
        )
        if labels and not search:
            columns += ", n.logical_name"
        if search:
            # The scorer joins paths with spaces. Keep only one run's paths in memory.
            columns += (
                ", n.logical_name, r.method, r.params_json,"
                " (SELECT group_concat(a.relpath, ' ') FROM run_artifact_refs x"
                " JOIN artifacts a ON a.id=x.artifact_id WHERE x.run_id=r.id) AS paths"
            )
        sql = prefix + f"SELECT {columns} FROM runs r{scope} JOIN nodes n ON n.id=r.node_id"
        if module_id:
            sql += " WHERE n.module_id=?"
            params.append(module_id)
        for row in self.conn.execute(sql + " ORDER BY r.created_at DESC, r.rowid", params):
            run = dict(row)
            evidence = run.pop("evidence_json")
            run["evidence"] = {} if evidence == "{}" else loads(evidence)
            if search:
                run["params"] = loads(run.pop("params_json"))
            yield run

    def search_fields(self, ids: set[str], promoted: set[str], literal: str) -> dict[str, dict]:
        """Fetch scoring fields only for eligible, in-scope candidates.

        A literal occurrence in live state supplements bounded FTS results.
        The caller supplies a conservative substring, never a LIKE pattern.
        """
        result = {}
        for marks, batch in _id_batches(ids):
            hits = sorted(promoted.intersection(batch))
            params = list(batch)
            where = ""
            if literal:
                parts = [
                    "instr(lower(n.logical_name),?)", "instr(lower(r.method),?)",
                    "instr(lower(r.id),?)", "instr(lower(r.params_json),?)",
                    "EXISTS (SELECT 1 FROM run_artifact_refs x JOIN artifacts a"
                    " ON a.id=x.artifact_id WHERE x.run_id=r.id AND instr(lower(a.relpath),?))",
                ]
                params.extend([literal] * len(parts))
                if hits:
                    parts.insert(0, "r.id IN (" + ",".join("?" for _ in hits) + ")")
                    params[len(batch):len(batch)] = hits
                where = " AND (" + " OR ".join(parts) + ")"
            sql = (
                "SELECT r.id,n.logical_name,r.method,r.params_json,"
                " (SELECT group_concat(a.relpath, ' ') FROM run_artifact_refs x"
                " JOIN artifacts a ON a.id=x.artifact_id WHERE x.run_id=r.id) AS paths"
                " FROM runs r JOIN nodes n ON n.id=r.node_id"
                f" WHERE r.id IN ({marks})" + where
            )
            for row in self._all(sql, tuple(params)):
                item = dict(row)
                item["params"] = loads(item.pop("params_json"))
                result[item["id"]] = item
        return result

    def context_page(self, ids: set[str], *, params: bool) -> dict[str, dict]:
        fields = ", r.params_json" if params else ""
        result = {}
        for placeholders, batch in _id_batches(ids):
            for row in self._all(
                "SELECT r.id, r.node_id, r.version, r.method, r.input_complete,"
                " r.started_at, r.ended_at, r.execution_status, r.validation_status,"
                " r.validity, r.review_status, r.invalidation_reason, n.logical_name,"
                f" m.name AS module{fields} FROM runs r JOIN nodes n ON n.id=r.node_id"
                f" JOIN modules m ON m.id=n.module_id WHERE r.id IN ({placeholders})",
                batch,
            ):
                run = dict(row)
                run["input_complete"] = bool(run["input_complete"])
                if params:
                    run["params"] = loads(run.pop("params_json"))
                result[run["id"]] = run
        return result

    def context_states(self, ids: set[str]) -> dict[str, dict]:
        result = {}
        for placeholders, batch in _id_batches(ids):
            for row in self._all(
                "SELECT id, execution_status, validity, review_status, evidence_json,"
                " validation_status, input_complete, script_ref"
                f" FROM runs WHERE id IN ({placeholders})",
                batch,
            ):
                run = dict(row)
                run["evidence"] = loads(run.pop("evidence_json"))
                result[run["id"]] = run
        return result

    def run_ids_with_prefix(self, prefix: str) -> list[str]:
        # Preserve case-sensitive, literal startswith semantics (including % and _).
        rows = self._all(
            "SELECT id FROM runs WHERE instr(id, ?) = 1 ORDER BY created_at", (prefix,)
        )
        return [row["id"] for row in rows]

    def runs(self, *, node_id: str | None = None, ids: list[str] | None = None) -> list[dict[str, Any]]:
        if ids is not None:
            if not ids:
                return []
            rows = [
                row for marks, batch in _id_batches(set(ids))
                for row in self._all(f"SELECT * FROM runs WHERE id IN ({marks})", batch)
            ]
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

    def version_summaries(self, node_id: str) -> list[dict]:
        rows = self._all(
            "SELECT id, version, execution_status, validation_status, review_status,"
            " validity, created_at, input_complete FROM runs WHERE node_id=? ORDER BY version",
            (node_id,),
        )
        return [{**dict(r), "input_complete": bool(r["input_complete"])} for r in rows]

    def version_parents(self, node_id: str) -> dict[str, list[tuple[str, str]]]:
        rows = self._all(
            "SELECT d.child_run_id, d.parent_run_id, d.role FROM run_dependencies d"
            " JOIN runs r ON d.child_run_id=r.id WHERE r.node_id=?"
            " ORDER BY d.child_run_id, d.parent_run_id, d.role",
            (node_id,),
        )
        result = {}
        for row in rows:
            result.setdefault(row["child_run_id"], []).append((row["parent_run_id"], row["role"]))
        return result

    def dependency_revisions(self, node_id: str | None = None) -> dict[str, dict]:
        sql = (
            "SELECT e.target_id, e.reason, e.payload_json FROM events e "
            "JOIN runs r ON r.id=e.target_id WHERE e.action='dependency_revised'"
        )
        rows = self._all(sql + " AND r.node_id=?", (node_id,)) if node_id else self._all(sql)
        return {
            r["target_id"]: {"reason": r["reason"], **loads(r["payload_json"], {})} for r in rows
        }

    def impact_bindings(self, paths: set[str]) -> list[dict]:
        result = []
        for marks, batch in _id_batches(paths):
            rows = self._all(
                "SELECT a.relpath, a.producing_run_id, x.run_id, x.role "
                "FROM artifacts a LEFT JOIN run_artifact_refs x ON a.id=x.artifact_id "
                f"WHERE a.relpath IN ({marks}) AND a.storage_status IN ('present','missing')",
                batch,
            )
            result.extend(dict(r) for r in rows)
        return result

    def unlinked_inputs(self) -> list[dict]:
        rows = self._all(
            "SELECT DISTINCT x.run_id, a.producing_run_id AS parent_id "
            "FROM run_artifact_refs x JOIN artifacts a ON x.artifact_id=a.id "
            "WHERE x.role='input' AND a.producing_run_id IS NOT NULL AND NOT EXISTS "
            "(SELECT 1 FROM run_dependencies d WHERE d.child_run_id=x.run_id "
            "AND d.parent_run_id=a.producing_run_id)"
        )
        return [dict(row) for row in rows]

    def interrupted_plan_ids(self) -> list[str]:
        return [
            r[0]
            for r in self._all(
                "SELECT id FROM operation_plans WHERE status IN ('applying','failed','partial') ORDER BY id"
            )
        ]

    def checkpoint_changes(self, checkpoint_id: str) -> dict | None:
        saved = self._one(
            "SELECT revision FROM events WHERE target_type='checkpoint' AND target_id=? "
            "AND action='checkpoint_saved' ORDER BY rowid DESC LIMIT 1",
            (checkpoint_id,),
        )
        if saved is None:
            return None
        rows = self._all(
            "SELECT action, count(*) AS n FROM events WHERE revision>? GROUP BY action ORDER BY action",
            (saved["revision"],),
        )
        return {"revision": saved["revision"], "actions": {r["action"]: r["n"] for r in rows}}

    def dependency_edges(self) -> list[tuple[str, str]]:
        rows = self._all("SELECT DISTINCT parent_run_id, child_run_id FROM run_dependencies")
        return [(r["parent_run_id"], r["child_run_id"]) for r in rows]

    def reachable(self, ids: set[str], *, upstream: bool) -> set[str]:
        """Include seeds. UNION handles repeated paths and damaged cyclic graphs."""
        if len(ids) > 500:
            # Share the visited set across batches for large multi-source queries.
            found = set(ids)
            frontier = found.copy()
            while frontier:
                edges = self.adjacent_edges(frontier, upstream=upstream)
                frontier = {a if upstream else b for a, b in edges} - found
                found.update(frontier)
            return found
        source, target = ("child_run_id", "parent_run_id") if upstream else (
            "parent_run_id", "child_run_id"
        )
        result = set(ids)
        for marks, batch in _id_batches(ids):
            rows = self._all(
                "WITH RECURSIVE scope(id) AS ("
                f" SELECT id FROM runs WHERE id IN ({marks})"
                f" UNION SELECT d.{target} FROM scope s"
                f" JOIN run_dependencies d ON d.{source}=s.id)"
                " SELECT id FROM scope", batch,
            )
            result.update(r["id"] for r in rows)
        return result

    def externally_referenced(self, artifacts: set[str], inside: set[str]) -> set[str]:
        result = set()
        for marks, batch in _id_batches(artifacts):
            rows = self._all(
                f"SELECT artifact_id,run_id FROM run_artifact_refs WHERE artifact_id IN ({marks})",
                batch,
            )
            result.update(r["artifact_id"] for r in rows if r["run_id"] not in inside)
        return result

    def branch_tips(self, ids: set[str]) -> dict[str, list[str]]:
        result = {i: [] for i in ids}
        for marks, batch in _id_batches(ids):
            for row in self._all(
                f"SELECT branch_id,run_id FROM branch_tips WHERE branch_id IN ({marks})", batch
            ):
                result[row["branch_id"]].append(row["run_id"])
        return result

    def upstream_edges(self, ids: set[str]) -> set[tuple[str, str]]:
        """Return only edges reachable upstream from the requested runs."""
        edges = set()
        for placeholders, batch in _id_batches(ids):
            rows = self._all(
                "WITH RECURSIVE scope(id) AS ("
                f" SELECT id FROM runs WHERE id IN ({placeholders})"
                " UNION SELECT d.parent_run_id FROM scope s"
                " JOIN run_dependencies d ON d.child_run_id=s.id)"
                " SELECT d.parent_run_id, d.child_run_id FROM scope s"
                " JOIN run_dependencies d ON d.child_run_id=s.id",
                batch,
            )
            edges.update((row["parent_run_id"], row["child_run_id"]) for row in rows)
        return edges

    def adjacent_edges(self, ids: set[str], *, upstream: bool) -> set[tuple[str, str]]:
        column = "child_run_id" if upstream else "parent_run_id"
        edges = set()
        for placeholders, batch in _id_batches(ids):
            rows = self._all(
                "SELECT parent_run_id, child_run_id FROM run_dependencies"
                f" WHERE {column} IN ({placeholders})",
                batch,
            )
            edges.update((r["parent_run_id"], r["child_run_id"]) for r in rows)
        return edges

    def trace_page(self, *, module, branch, q, offset, limit):
        scope = ""
        args = []
        if branch:
            scope = (
                "WITH RECURSIVE scope(id) AS ("
                " SELECT run_id FROM branch_tips WHERE branch_id=?"
                " UNION SELECT d.parent_run_id FROM scope s"
                " JOIN run_dependencies d ON d.child_run_id=s.id)"
            )
            args.append(branch)
        sql = scope + " SELECT r.id FROM runs r JOIN nodes n ON n.id=r.node_id"
        if branch:
            sql += " JOIN scope s ON s.id=r.id"
        sql += " WHERE 1"
        if module:
            sql += " AND n.module_id=?"
            args.append(module)
        if q:
            sql += " AND (instr(lower(n.logical_name),lower(?)) OR instr(r.id,lower(?)))"
            args.extend([q, q])
        sql += " ORDER BY r.rowid DESC LIMIT ? OFFSET ?"
        return [row["id"] for row in self._all(sql, (*args, limit, offset))]

    def trace_neighbors(self, run_id, offset, limit):
        rows = self._all(
            "SELECT parent_run_id AS id FROM run_dependencies WHERE child_run_id=?"
            " UNION SELECT child_run_id FROM run_dependencies WHERE parent_run_id=?"
            " ORDER BY id LIMIT ? OFFSET ?", (run_id, run_id, limit, offset)
        )
        return [row["id"] for row in rows]

    def trace_edges(self, ids):
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        return [dict(row) for row in self._all(
            "SELECT DISTINCT parent_run_id AS parent, child_run_id AS child FROM run_dependencies"
            f" WHERE parent_run_id IN ({marks}) AND child_run_id IN ({marks})"
            " ORDER BY parent, child", (*ids, *ids)
        )]

    def graph_methods(self) -> dict[str, str]:
        return {r["id"]: r["method"] for r in self._all("SELECT id, method FROM runs")}

    def graph_nodes(
        self, *, ids: set[str] | None = None, module_id: str | None = None,
        include_completeness: bool = False,
    ) -> list[dict[str, Any]]:
        extra = ", r.input_complete" if include_completeness else ""
        sql = (
            "SELECT r.id AS run_id, n.logical_name AS node, r.node_id,"
            f" m.name AS module, m.id AS module_id, r.version, r.method{extra},"
            " r.execution_status, r.validation_status, r.validity, r.review_status"
            " FROM runs r JOIN nodes n ON n.id = r.node_id JOIN modules m ON m.id = n.module_id"
        )
        if ids is not None:
            return [
                dict(row)
                for placeholders, batch in _id_batches(ids)
                for row in self._all(sql + f" WHERE r.id IN ({placeholders}) ORDER BY r.id", batch)
            ]
        if module_id:
            rows = self._all(sql + " WHERE m.id = ? ORDER BY r.id", (module_id,))
        else:
            rows = self._all(sql + " ORDER BY r.id")
        return [dict(row) for row in rows]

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

    def artifacts_by_id(self, ids: set[str]) -> dict[str, dict]:
        return {
            row["id"]: _artifact(row)
            for marks, batch in _id_batches(ids)
            for row in self._all(f"SELECT * FROM artifacts WHERE id IN ({marks})", batch)
        }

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
        return self.refs_for_runs({run_id}).get(run_id, [])

    def refs_for_runs(self, ids: set[str]) -> dict[str, list[dict]]:
        result: dict[str, list[dict]] = {}
        for placeholders, batch in _id_batches(ids):
            for row in self._all(
                "SELECT r.run_id, r.role, a.* FROM run_artifact_refs r"
                " JOIN artifacts a ON a.id=r.artifact_id"
                f" WHERE r.run_id IN ({placeholders}) ORDER BY r.run_id, r.role",
                batch,
            ):
                data = _artifact(row)
                data["ref_role"] = data.pop("role")
                result.setdefault(data.pop("run_id"), []).append(data)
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

    def branch_page(self, module_id: str | None, offset: int, limit: int) -> list[dict[str, Any]]:
        where = "WHERE module_id = ?" if module_id else ""
        args = (module_id, limit, offset) if module_id else (limit, offset)
        rows = self._all(
            f"SELECT b.*, t.run_id FROM (SELECT id, name, module_id, status FROM branches {where}"
            " ORDER BY name LIMIT ? OFFSET ?) b LEFT JOIN branch_tips t ON t.branch_id = b.id"
            " ORDER BY b.name, t.run_id", args,
        )
        branches: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row["id"] not in branches:
                branch = dict(row)
                branch.pop("run_id")
                branch["tips"] = []
                branches[row["id"]] = branch
            if row["run_id"] is not None:
                branches[row["id"]]["tips"].append(row["run_id"])
        return list(branches.values())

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

    # -- decisions -----------------------------------------------------------
    def insert_claim(self, key, text, evidence):
        self.conn.execute(
            "INSERT INTO decisions(id,run_id,type,text,evidence_json,created_at)"
            " VALUES (?,?,'claim_v1',?,?,?)",
            (key, evidence["links"][0]["run_id"], text, dumps(evidence), now_iso()),
        )
        return self.claim(key)

    @staticmethod
    def _claim(row):
        item = dict(row)
        # The first run satisfies the legacy FK. Only links define attribution.
        item.pop("run_id")
        item.pop("branch_id")
        item.update(loads(item.pop("evidence_json")))
        return item

    def claim(self, key):
        row = self._one("SELECT * FROM decisions WHERE id=? AND type='claim_v1'", (key,))
        if not row:
            raise NotFoundError("找不到陈述版本")
        return self._claim(row)

    def claims(self):
        rows = self._all("SELECT * FROM decisions WHERE type='claim_v1' ORDER BY rowid DESC")
        return [self._claim(row) for row in rows]

    def decision_references(self) -> set[str]:
        """Keep reviewed choices and explicit links, including historical evidence."""
        refs = {r["run_id"] for r in self._all(
            "SELECT run_id FROM decisions WHERE type='task_choice_v1' AND review_status='accepted'"
        ) if r["run_id"]}
        refs.update(link["run_id"] for claim in self.claims() for link in claim["links"])
        return refs

    def insert_decision(self, run_id, branch_id, reason, evidence):
        key = new_id()
        self.conn.execute(
            "INSERT INTO decisions(id,run_id,branch_id,type,text,evidence_json,created_at)"
            " VALUES (?,?,?,'task_choice_v1',?,?,?)",
            (key, run_id, branch_id, reason, dumps(evidence), now_iso()),
        )
        return self.decision(key)

    @staticmethod
    def _decision(row):
        item = dict(row)
        item.update(loads(item.pop("evidence_json")))
        item["reason"] = item.pop("text")
        return item

    def decision(self, key):
        row = self._one("SELECT * FROM decisions WHERE id=? AND type='task_choice_v1'", (key,))
        if not row:
            raise NotFoundError("找不到任务决策")
        return self._decision(row)

    def decisions_for(self, task_id):
        rows = self._all(
            "SELECT * FROM decisions WHERE type='task_choice_v1' AND instr(evidence_json,?)>0"
            " ORDER BY rowid DESC",
            (task_id,),
        )
        return [item for row in rows if (item := self._decision(row))["task_id"] == task_id]

    def review_decision(self, key, status, reviewer):
        self.conn.execute(
            "UPDATE decisions SET review_status=?,reviewer=?,reviewed_at=?"
            " WHERE id=? AND review_status='exploratory'",
            (status, reviewer, now_iso(), key),
        )
        return self.decision(key)

    # -- checkpoints ---------------------------------------------------------
    def insert_checkpoint(self, checkpoint: dict[str, Any]) -> str:
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_checkpoint_session_time "
            "ON checkpoints(session_key, created_at)"
        )
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_checkpoint_time ON checkpoints(created_at)")
        self.conn.execute(
            """CREATE INDEX IF NOT EXISTS idx_checkpoint_usage ON checkpoints(session_key)
               WHERE instr(task_json, '"token_usage"') > 0"""
        )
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

    def checkpoint(self, checkpoint_id: str, *, include_context: bool = False) -> dict[str, Any]:
        row = self._one("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,))
        if row is None:
            raise NotFoundError("检查点不存在", details={"checkpoint_id": checkpoint_id})
        return _checkpoint(row, include_context=include_context)

    def has_structured_task(self, session_key, title):
        return self._one(
            "SELECT 1 FROM checkpoints WHERE session_key=? AND instr(task_json,?)>0"
            " AND instr(task_json,?)>0 LIMIT 1", (session_key, '"task_id"', dumps(title))
        ) is not None

    def task_history(
        self, session_key=None, *, module_id=None, branch_id=None, identifier=None,
        include_context=False,
    ):
        """Preserve schema 4. Filter on scope first and verify identity on decoded records."""
        scope = {"session_key":session_key, "module_id":module_id, "branch_id":branch_id}
        args = [value for value in scope.values() if value is not None]
        clauses = [f"{key}=?" for key, value in scope.items() if value is not None]
        if identifier:
            clauses.append("instr(task_json,?)>0")
            args.append(identifier)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        for row in self.conn.execute(
            f"SELECT * FROM checkpoints{where} ORDER BY rowid DESC", args
        ):
            yield _checkpoint(row, include_context=include_context)

    def checkpoint_usage(self, session_key, module_id=None, branch_id=None):
        sql = """SELECT task_json FROM checkpoints WHERE session_key=?
                 AND instr(task_json, '"token_usage"') > 0"""
        args = [session_key]
        for column, value in (("module_id", module_id), ("branch_id", branch_id)):
            if value is not None:
                sql += f" AND {column}=?"
                args.append(value)
        for row in self.conn.execute(sql, args):
            evidence = loads(row["task_json"]).get("evidence", {})
            if "token_usage" in evidence:
                yield evidence["token_usage"]

    def latest_checkpoint(
        self, session_key: str | None = None, *,
        module_id: str | None = None, branch_id: str | None = None, include_context: bool = False,
    ) -> dict[str, Any] | None:
        scope = {"session_key": session_key, "module_id": module_id, "branch_id": branch_id}
        filters = {column: value for column, value in scope.items() if value is not None}
        where = " WHERE " + " AND ".join(f"{column} = ?" for column in filters) if filters else ""
        row = self._one(
            f"SELECT * FROM checkpoints{where} ORDER BY created_at DESC, rowid DESC LIMIT 1",
            tuple(filters.values()),
        )
        return _checkpoint(row, include_context=include_context) if row else None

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

    def pending_plan_headers(self) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self._all(
                "SELECT id,kind,status FROM operation_plans "
                "WHERE status IN ('prepared','applying','failed','partial') ORDER BY created_at DESC"
            )
        ]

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
    def has_live_token(self, plan_id, now):
        return self._one(
            "SELECT 1 FROM plan_tokens WHERE plan_id=? AND consumed_at IS NULL"
            " AND julianday(expires_at)>julianday(?) LIMIT 1", (plan_id, now)
        ) is not None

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
