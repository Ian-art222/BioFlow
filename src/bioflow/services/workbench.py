"""Read-only projections for a single fixed project."""

import re
from collections import Counter, OrderedDict
from contextlib import contextmanager
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock

from .. import SCHEMA_VERSION, __version__
from ..core.errors import StorageError
from ..core.ids import now_iso
from ..runtime import CONFIG_FILE, STATE_DB, STATE_DIR, Session, resolve_root
from . import claim_review, inventory_watch, overview
from .artifacts import artifact_availability
from .eligibility import assess_runs
from .external_jobs import list_external_jobs
from .graph_report import GraphReport

WEB_API = 1


class ReadOnlyProject:
    def __init__(self, project: Path | str | None):
        self.root = resolve_root(project=project)
        self.identity = self._identity()
        self.lock = Lock()
        self.cursors = OrderedDict()
        self.observer = None
        self.snapshot = None
        self.batch = 0
        self.graph_report = None
        self.graph_cursor = None
        self.project_id = None
        with self.session() as session:
            self.project_id = session.project_id

    def _identity(self):
        folder = self.root / STATE_DIR
        database = folder / STATE_DB
        if any(p.is_symlink() for p in (self.root, folder, database, self.root / CONFIG_FILE)):
            raise StorageError("只读工作台不接受符号链接的项目配置或状态库")
        stat = database.stat()
        return stat.st_dev, stat.st_ino

    @contextmanager
    def session(self):
        if self._identity() != self.identity:
            raise StorageError("项目状态库已更换，请重新启动只读工作台")
        with Session.open(project=self.root, interface="web", read_only=True) as session:
            if (
                session.db.schema_version != SCHEMA_VERSION
                or session.meta["schema_version"] != SCHEMA_VERSION
            ):
                raise StorageError("状态库版本不匹配，只读工作台不会迁移项目")
            if self._identity() != self.identity or (
                self.project_id is not None and session.project_id != self.project_id
            ):
                raise StorageError("项目身份已变化")
            yield session

    def review(self, plan_id, token, page=None):
        from . import proposals

        with self.session() as reader:
            if page is None:
                return proposals.authorized(reader, plan_id, token)
            with Session.open(project=self.root, interface="web") as writer:
                if self._identity() != self.identity or writer.project_id != self.project_id:
                    raise StorageError("审阅项目身份已变化")
                return proposals.record_review(writer, plan_id, token, page)

    def status(self):
        with self.session() as session:
            return {
                "version": __version__,
                "web_api": WEB_API,
                "read_only": session.db.read_only,
                "revision": session.revision,
                "schema_version": session.db.schema_version,
            }

    def overview(self):
        with self.session() as session:
            return self._summary(session)

    def _summary(self, session, observer=None):
        data = overview.dashboard(session, with_eligibility=True, observer=observer, include_sources=False)
        if observer is not None:
            self.graph_report = GraphReport(session, data, self.graph_report)
        counts = data["counts"]
        state = "ready"
        if not counts["modules"]:
            state = "new_project"
        elif not counts["runs"]:
            state = "no_runs"
        health = data["health"]
        runs = []
        for item in data["runs"]:
            row = {
                k: item[k]
                for k in (
                    "run_id",
                    "node",
                    "module",
                    "version",
                    "execution_status",
                    "review_status",
                )
            }
            row["reusable"] = item["eligibility"]["reusable"]
            runs.append(row)
        runs.sort(key=lambda r: (r["reusable"], r["module"], r["node"], -r["version"], r["run_id"]))
        return {
            "observed_at": now_iso(),
            "state": state,
            "project": data["project"],
            "counts": counts,
            "accepted": [b["name"] for b in data["branches"] if b["status"] == "accepted" and b["usable"]],
            "needs_review": sum(not r["reusable"] for r in runs),
            "blocked": health["by_severity"].get("error", 0),
            "pending_plans": data["pending_plans"],
            "health": {**health, "issues": health["issues"][:8]},
            "runs": runs[:50],
        }

    def close(self):
        with self.lock:
            if self.observer:
                self.observer.close()
                self.observer = None

    @staticmethod
    def _proofs(session):
        return {
            a["id"]: artifact_availability(session.root, a)
            for a in session.repo.artifacts() if a["storage_status"] == "present"
        }

    def _observe(self, session):
        observer = inventory_watch.DirectorySignals()
        try:
            proofs = self._proofs(session) if observer.fd < 0 else None
            summary = self._summary(session, observer)
        except BaseException:
            observer.close()
            raise
        if self.observer:
            self.observer.close()
        self.observer = observer
        self.proofs = proofs
        self.snapshot = summary
        self.batch += 1

    def stream(self, cursor):
        """Read committed events without taking the overview/observer lock."""
        with self.session() as session:
            session.repo.conn.execute("BEGIN")
            try:
                revision = session.revision
                rows, more, reset = session.repo.event_page(cursor)
            finally:
                session.repo.conn.rollback()
            expired = bool(reset and cursor)
            if not rows and reset:
                cursor = None
            if rows:
                cursor = str(rows[-1]["seq"]) + "_" + rows[-1]["id"]
            return {"web_api": WEB_API, "revision": revision, "cursor": cursor,
                    "kind": "snapshot" if reset else ("delta" if rows else "unchanged"),
                    "events": rows, "more": more, "resync": expired,
                    "checked_at": now_iso()}

    def changes(self, cursor):
        """Share observations across tabs. An expired client always gets a new snapshot."""
        with self.lock, self.session() as session:
            previous = self.cursors.get(cursor)
            revision = session.revision
            recent = session.repo.event_tail()
            seq = recent[0]["seq"] if recent else 0
            if previous:
                old_seq, old_id, old_revision, old_batch = previous
                if (
                    old_seq
                    and not any(row["seq"] == old_seq and row["id"] == old_id for row in recent)
                    or old_revision > revision
                    or (not old_seq and len(recent) > 64)
                ):
                    previous = None
            if (
                not previous
                or self.snapshot is None
                or self.snapshot["project"]["revision"] != revision
                or self.observer.changed(lambda: self._proofs(session) != self.proofs)
            ):
                try:
                    self._observe(session)
                except BaseException:
                    # A failed observation may already have consumed notifications.
                    self.snapshot = None
                    raise

            if revision != session.revision:
                raise StorageError("项目发生变化，请重试")
            state = (seq, recent[0]["id"] if recent else None, revision, self.batch)
            if previous == state:
                token = cursor
                kind = "unchanged"
            else:
                token = next((key for key, value in self.cursors.items() if value == state), None)
                token = token or token_urlsafe(18)
                self.cursors[token] = state
                while len(self.cursors) > 64:
                    self.cursors.popitem(last=False)
                kind = "delta" if previous else "snapshot"
            events = (
                [row for row in reversed(recent) if row["seq"] > old_seq]
                if previous
                else recent[:10][::-1]
            )
            data = {
                "web_api": WEB_API,
                "cursor": token,
                "kind": kind,
                "revision": revision,
                "event_seq": seq,
                "file_batch": self.batch,
                "events": events,
                "checked_at": now_iso(),
                "observation": {
                    "mode": "local" if self.observer.fd >= 0 else "manual",
                    "excluded": sorted(
                        set(session.protected_paths())
                        | {
                            str(path.parent.relative_to(session.root))
                            for path, _ in self.observer.boundaries
                        }
                    ),
                    "watched_dirs": len(self.observer.dirs) if self.observer.fd >= 0 else 0,
                },
            }
            self.graph_cursor = token
            if not previous or old_batch != self.batch:
                data["overview"] = self.snapshot
            return data

    def graph(self, since=None):
        # Standalone clients also need file invalidation at an unchanged revision.
        self.changes(self.graph_cursor)
        with self.lock, self.session() as session:
            report = self.graph_report
            if self.snapshot is None or not report or report.revision != session.revision:
                raise StorageError("项目发生变化，请重试")
            return report.response(self.batch, since)

    def claims(self, **params):
        with self.session() as session:
            return claim_review.page(session, **params)

    def trace(self, *, module="", branch="", q="", run="", offset=0):
        with self.session() as session:
            revision = session.revision
            repo = session.repo
            data = {"revision": revision, "focus": run}
            if run:
                neighbors = repo.trace_neighbors(run, offset, 25)
                ids = [run, *neighbors[:24]]
                data["more"] = len(neighbors) > 24
                data.update(_run_detail(session, run))
            else:
                matches = repo.trace_page(
                    module=module, branch=branch, q=q, offset=offset, limit=26
                )
                ids = matches[:25]
                data["more"] = len(matches) > 25
                for key, rows in (("modules", repo.modules()), ("branches", repo.branches())):
                    data[key] = [{"id": row["id"], "name": row["name"]} for row in rows]
            nodes = {n["run_id"]: n for n in repo.graph_nodes(ids=set(ids))}
            edges = repo.trace_edges(ids)
            if session.revision != revision:
                raise StorageError("项目发生变化，请重试")
            counts = Counter(e["parent"] for e in edges)
            data["nodes"] = [
                {**nodes[rid], "shared": counts[rid] > 1} for rid in ids if rid in nodes
            ]
            data["edges"] = edges
            return data


def _public_params(value):
    if isinstance(value, dict):
        return {
            k: "已隐藏"
            if re.search(r"password|secret|token|api[_-]?key|credential|密码|密钥", k, re.I)
            else _public_params(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_public_params(v) for v in value]
    if isinstance(value, str) and (value.startswith(("/", "~/")) or "://" in value):
        return "已隐藏"
    return value


def _run_detail(session, rid):
    row = session.repo.run(rid)
    refs = session.repo.refs_of_run(rid)
    eligibility = assess_runs(session, {rid}, known_refs={rid: refs})[rid]
    jobs = list_external_jobs(session, run_ref=rid)
    return {
        "params": _public_params(row["params"]),
        "files": [{"relpath": f["relpath"], "role": f["ref_role"]} for f in refs],
        "jobs": jobs["jobs"],
        "jobs_truncated": jobs["truncated"],
        "reasons": eligibility["reasons"]["reusable"],
        "review_sources": eligibility["review_sources"],
    }
