"""SQLite FTS5 search index for project context.

The index is an optimisation, never the source of truth. Every hit is re-checked
against the live ``runs`` table, so a stale index can never resurrect an
invalidated or rejected conclusion (TDD 9.2). Writes update the index in the
same transaction as the state change; ``bioflow index rebuild`` repairs it.

Chinese text uses the FTS5 ``trigram`` tokenizer when the installed SQLite
supports it, otherwise ``unicode61`` plus a parameterised ``LIKE`` fallback for
short queries.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..core.errors import NotFoundError
from ..core.ids import now_iso
from ..runtime import Session
from ..storage.repositories import Repository
from . import warm_cache

FTS_TABLE = "context_fts"
MANAGED_SOURCES = ("run", "artifact", "checkpoint")


def _fts_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (FTS_TABLE,)
    ).fetchone()
    return row is not None


def _tokenizer(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT value FROM context_index_meta WHERE key = 'tokenizer'").fetchone()
    if row:
        return str(row["value"])
    if not _fts_exists(conn):
        return None
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (FTS_TABLE,)
    ).fetchone()
    return "trigram" if row and "trigram" in (row["sql"] or "").lower() else "unicode61"


def ensure_fts(conn: sqlite3.Connection) -> bool:
    """Create the FTS table if needed; returns False when FTS5 is unavailable."""
    if _fts_exists(conn):
        return True
    for tokenizer in ("trigram", "unicode61"):
        try:
            conn.execute(
                f"CREATE VIRTUAL TABLE {FTS_TABLE} USING fts5("
                "doc_id UNINDEXED, source_type UNINDEXED, source_id UNINDEXED,"
                f" content, tokenize='{tokenizer}')"
            )
        except sqlite3.Error:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO context_index_meta(key, value) VALUES ('tokenizer', ?)",
            (tokenizer,),
        )
        return True
    return False


def _upsert(
    repo: Repository,
    *,
    source_type: str,
    source_id: str,
    content: str,
    relpath: str | None = None,
) -> str:
    doc_id = repo.upsert_context_doc(
        {
            "source_type": source_type,
            "source_id": source_id,
            "source_relpath": relpath,
            "source_fingerprint": None,
            "content": content,
        }
    )
    repo.conn.execute(f"DELETE FROM {FTS_TABLE} WHERE doc_id = ?", (doc_id,))
    repo.conn.execute(
        f"INSERT INTO {FTS_TABLE}(doc_id, source_type, source_id, content) VALUES (?,?,?,?)",
        (doc_id, source_type, source_id, content),
    )
    return doc_id


def _run_content(repo: Repository, run: dict[str, Any]) -> str:
    node = repo.find_node(run["node_id"]) if hasattr(repo, "find_node") else None
    if node is None:
        row = repo.conn.execute(
            "SELECT logical_name, method_type FROM nodes WHERE id = ?", (run["node_id"],)
        ).fetchone()
        node = dict(row) if row else {}
    artifacts = [a["relpath"] for a in repo.refs_of_run(run["id"])]
    parts = [
        str(node.get("logical_name") or ""),
        str(node.get("method_type") or ""),
        str(run.get("method") or ""),
        run["id"],
        f"v{run['version']}",
        json.dumps(run.get("params") or {}, ensure_ascii=False),
        json.dumps(run.get("evidence") or {}, ensure_ascii=False),
        str(run.get("invalidation_reason") or ""),
        *artifacts,
    ]
    return "\n".join(part for part in parts if part)


def refresh_run(tx, run_id: str) -> None:
    """Update one run document inside an existing write transaction."""
    try:
        repo = Repository(tx.conn)
        if not ensure_fts(tx.conn):
            return
        run = repo.find_run(run_id)
        if run is None:
            return
        _upsert(repo, source_type="run", source_id=run_id, content=_run_content(repo, run))
    except sqlite3.Error:
        # Index failures must never fail the scientific/state write; rebuild repairs it.
        return


def refresh_artifact(tx, artifact_id: str) -> None:
    try:
        repo = Repository(tx.conn)
        if not ensure_fts(tx.conn):
            return
        artifact = repo.find_artifact(artifact_id)
        if artifact is None:
            return
        content = "\n".join(
            [
                artifact["relpath"],
                artifact["kind"],
                artifact["id"],
                json.dumps(artifact.get("fingerprint") or {}, ensure_ascii=False),
            ]
        )
        _upsert(
            repo,
            source_type="artifact",
            source_id=artifact_id,
            content=content,
            relpath=artifact["relpath"],
        )
        if artifact.get("producing_run_id"):
            refresh_run(tx, artifact["producing_run_id"])
    except (sqlite3.Error, NotFoundError):
        return


def refresh_checkpoint(tx, checkpoint_id: str) -> None:
    try:
        repo = Repository(tx.conn)
        if not ensure_fts(tx.conn):
            return
        checkpoint = repo.checkpoint(checkpoint_id)
        task = checkpoint["task"]
        content = "\n".join(
            [
                str(task.get("task") or ""),
                json.dumps(task.get("completed_steps") or [], ensure_ascii=False),
                json.dumps(task.get("open_errors") or [], ensure_ascii=False),
                json.dumps(task.get("evidence") or {}, ensure_ascii=False),
            ]
        )
        _upsert(
            repo, source_type="checkpoint", source_id=checkpoint_id, content=content
        )
    except (sqlite3.Error, NotFoundError):
        return


def rebuild(session: Session) -> dict[str, Any]:
    """Rebuild the whole index without changing project state/revision."""
    with session.write(bump_revision=False) as tx:
        if not ensure_fts(tx.conn):
            raise sqlite3.OperationalError("此 SQLite 未编译 FTS5，无法建立检索索引")
        repo = Repository(tx.conn)
        tx.conn.execute(f"DELETE FROM {FTS_TABLE}")
        tx.conn.execute(
            "DELETE FROM context_docs WHERE source_type IN (?,?,?)", MANAGED_SOURCES
        )
        counts = {"run": 0, "artifact": 0, "checkpoint": 0}
        for run in repo.runs():
            _upsert(repo, source_type="run", source_id=run["id"],
                    content=_run_content(repo, run))
            counts["run"] += 1
        for artifact in repo.artifacts():
            content = "\n".join(
                [artifact["relpath"], artifact["kind"], artifact["id"],
                 json.dumps(artifact.get("fingerprint") or {}, ensure_ascii=False)]
            )
            _upsert(repo, source_type="artifact", source_id=artifact["id"],
                    content=content, relpath=artifact["relpath"])
            counts["artifact"] += 1
        for checkpoint in repo.conn.execute(
            "SELECT * FROM checkpoints ORDER BY created_at"
        ).fetchall():
            checkpoint = dict(checkpoint)
            task = json.loads(checkpoint["task_json"] or "{}")
            content = "\n".join(
                [str(task.get("task") or ""),
                 json.dumps(task.get("completed_steps") or [], ensure_ascii=False),
                 json.dumps(task.get("open_errors") or [], ensure_ascii=False)]
            )
            _upsert(repo, source_type="checkpoint", source_id=checkpoint["id"],
                    content=content)
            counts["checkpoint"] += 1
        tx.conn.execute(
            "INSERT OR REPLACE INTO context_index_meta(key, value) VALUES ('revision', ?)",
            (str(session.revision),),
        )
        tx.conn.execute(
            "INSERT OR REPLACE INTO context_index_meta(key, value) VALUES ('rebuilt_at', ?)",
            (now_iso(),),
        )
        session.event(
            tx,
            "search_index_rebuilt",
            target_type="project",
            payload={"documents": counts},
        )
    return {"documents": counts, "revision": session.revision,
            "tokenizer": _tokenizer(session.db.connection)}


def stats(session: Session) -> dict[str, Any]:
    conn = session.db.connection
    rows = conn.execute(
        "SELECT source_type, COUNT(*) AS c FROM context_docs"
        " WHERE source_type IN (?,?,?) GROUP BY source_type",
        MANAGED_SOURCES,
    ).fetchall()
    counts = {row["source_type"]: int(row["c"]) for row in rows}
    meta = {
        row["key"]: row["value"]
        for row in conn.execute("SELECT key, value FROM context_index_meta WHERE key IN ('revision','rebuilt_at')").fetchall()
    }
    return {
        "warm_cache": warm_cache.stats(session),
        "fts_available": _fts_exists(conn),
        "tokenizer": _tokenizer(conn),
        "documents": counts,
        "indexed_revision": int(meta["revision"]) if "revision" in meta else None,
        "current_revision": session.revision,
        "stale": meta.get("revision") is not None
        and int(meta["revision"]) != session.revision,
        "rebuilt_at": meta.get("rebuilt_at"),
    }


def search(session: Session, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
    """Return ranked documents; callers must re-check live validity/status."""
    text = (query or "").strip()
    if not text:
        return []
    conn = session.db.connection
    if not _fts_exists(conn):
        return []
    tokenizer = _tokenizer(conn)
    results: list[dict[str, Any]] = []
    use_match = tokenizer != "trigram" or len(text) >= 3
    if use_match:
        phrase = '"' + text.replace('"', '""') + '"'
        try:
            rows = conn.execute(
                f"SELECT doc_id, source_type, source_id,"
                f" bm25({FTS_TABLE}) AS score,"
                f" snippet({FTS_TABLE}, 3, '[', ']', '…', 8) AS snippet"
                f" FROM {FTS_TABLE} WHERE {FTS_TABLE} MATCH ?"
                " ORDER BY score LIMIT ?",
                (phrase, limit),
            ).fetchall()
            results = [dict(row) for row in rows]
        except sqlite3.Error:
            results = []
    if not results:
        escaped = (
            text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        rows = conn.execute(
            f"SELECT doc_id, source_type, source_id, 0.0 AS score,"
            f" substr(content, 1, 160) AS snippet FROM {FTS_TABLE}"
            " WHERE content LIKE ? ESCAPE '\\' LIMIT ?",
            (f"%{escaped}%", limit),
        ).fetchall()
        results = [dict(row) for row in rows]
    return results


def run_hits(session: Session, text: str, limit: int) -> tuple[set[str], str | None]:
    """Never let a known stale or unreadable index contribute a ranking bonus."""
    conn = session.db.connection
    try:
        if not _fts_exists(conn):
            return set(), "missing"
        meta = conn.execute("SELECT value FROM context_index_meta WHERE key='revision'").fetchone()
        if meta and str(meta[0]) != str(session.revision):
            return set(), "stale"
        hits = {row["source_id"] for row in search(session, text, limit=limit)
                if row["source_type"] == "run"}
    except sqlite3.Error:
        return set(), "unavailable"
    return hits, None if hits else "no_hits"
