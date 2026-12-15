"""Compare a live first page with its previous projection. Never serve cached facts."""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from pathlib import Path
from threading import Lock
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ..core.errors import UsageError
from ..core.ids import canonical_json, json_digest
from .local_json import read_json
from .task_identity import identity

ROWS = {
    "current_runs": "run_id",
    "historic_runs": "run_id",
    "current_artifacts": "artifact_id",
    "unavailable_artifacts": "artifact_id",
}


class Baselines:
    """Store IDs and hashes, not paths, parameters, evidence or checkpoint text."""

    def __init__(self, capacity: int = 64):
        self.capacity = capacity
        self._entries: OrderedDict[str, bytes] = OrderedDict()
        self._lock = Lock()

    def touch(self, token: str) -> bytes | None:
        with self._lock:
            raw = self._entries.get(token)
            if raw is not None:
                self._entries.move_to_end(token)
        return raw

    def get(self, token: str) -> dict | None:
        raw = self.touch(token)
        return json.loads(raw) if raw is not None else None

    def put(self, token: str, marks: dict):
        # Insertion order encodes the previous ranking. Do not sort these keys.
        raw = json.dumps(marks, separators=(",", ":")).encode()
        if len(raw) > 32 * 1024:
            return
        with self._lock:
            self._entries[token] = raw
            self._entries.move_to_end(token)
            if len(self._entries) > self.capacity:
                self._entries.popitem(last=False)


baselines = Baselines()


class _Snapshot(BaseModel):
    model_config = ConfigDict(strict=True)
    kind: Literal["snapshot"]
    token: str
    context: dict


class _Export(BaseModel):
    ok: Literal[True]
    data: _Snapshot


def _tag(value) -> str:
    return json_digest(value)[:20]


def _marks(page):
    marks = {}
    for key, value in page.items():
        if key not in ROWS:
            marks[key] = _tag(value)
            continue
        identity = ROWS[key]
        rows = {}
        for row in value:
            rid = row[identity]
            if not isinstance(rid, str) or rid in rows:
                raise UsageError("上下文快照中的记录 ID 无效或重复")
            rows[rid] = {field: _tag(v) for field, v in row.items() if field != identity}
        marks[key] = rows
    return marks


def _row_changes(old, new, rows, identity):
    upsert = []
    clear = {}
    for row in rows:
        rid = row[identity]
        if rid not in old:
            upsert.append(row)
        elif old[rid] != new[rid]:
            fields = {k: row[k] for k, v in new[rid].items() if old[rid].get(k) != v}
            if fields:
                upsert.append({identity: rid, **fields})
            dropped = sorted(old[rid].keys() - new[rid].keys())
            if dropped:
                clear[rid] = dropped
    removed = [rid for rid in old if rid not in new]
    # Removing stale IDs and appending new rows often already gives the correct order.
    natural = [rid for rid in old if rid in new] + [rid for rid in new if rid not in old]
    order = list(new) if natural != list(new) else []
    return {
        k: v
        for k, v in {"upsert": upsert, "clear": clear, "removed": removed, "order": order}.items()
        if v
    }


def _diff(old, new, page):
    changed = {}
    rows = {}
    for key, value in page.items():
        if key in ROWS:
            updates = _row_changes(old.get(key, {}), new[key], value, ROWS[key])
            if updates:
                rows[key] = updates
        elif old.get(key) != new[key]:
            changed[key] = value
    unset = sorted(old.keys() - new.keys())
    return {k: v for k, v in {"set": changed, "unset": unset, "rows": rows}.items() if v}


def owner_tag(project_id, session_key, module_id, branch_id, task=None):
    if not session_key or not session_key.strip():
        return None
    scope = [project_id, session_key, module_id, branch_id]
    if task and task.get("task_id"):
        scope.extend(identity(task))
    return _tag(scope)


def memory_owner(project_id, session_key, module_id, branch_id, task):
    return _tag(["memory", project_id, session_key, module_id, branch_id, *identity(task)])


def export_marks(token, project_id, spec, task, *, memory=False):
    owner = owner_tag(project_id, spec.session_key, spec.module_id, spec.branch_id, task)
    if memory and owner:
        owner = memory_owner(
            project_id, spec.session_key, spec.module_id, spec.branch_id, task
        )
    raw = baselines.touch(token)
    if not owner or raw is None or json.loads(raw).get("owner") != owner:
        raise UsageError(
            "没有同一会话、模块及分支的比较摘要，请使用明确的 session_key 重新获取快照"
        )
    # Keep encoded order through sorted serialization of the checkpoint task.
    text = raw.decode()
    return _tag([token, text]) + "." + text


def _restore_marks(task, owner):
    token = task.get("context_token")
    raw = task.get("_context_marks")
    if not owner or not token or not isinstance(raw, str):
        raise UsageError("请指定带有上下文摘要的会话键，或用 start 获取新快照")
    check, _, text = raw.partition(".")
    try:
        if check != _tag([token, text]):
            raise ValueError
        record = json.loads(text)
        if record["owner"] != owner or not isinstance(record["marks"], dict):
            raise ValueError
        return record["marks"]
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise UsageError("检查点摘要损坏或范围不匹配，请用 start 获取新快照") from exc


class Refresh:
    """An explicit snapshot or refresh request. Tokens bind the view, not the revision."""

    def __init__(
        self,
        scope: str,
        budget: int,
        since: str | None,
        source: Path | None,
        *,
        owner=None,
        checkpoint=None,
        memory=False,
    ):
        self.prefix = "1." + _tag([scope, budget]) + "."
        self.owner = owner
        self.previous = None
        task = checkpoint["task"] if checkpoint else {}
        self.memory = memory
        # "checkpoint" alone cannot identify the structured snapshot held by the client.
        if since == "lost" or (since == "checkpoint" and task.get("task_id")):
            since = "start"
        if memory:
            task = {
                "context_token": task.get("memory_token"),
                "_context_marks": task.get("_memory_marks"),
            }
        saved = task.get("context_token")
        if since == "checkpoint" or (since and since == saved):
            self.previous = _restore_marks(task, owner)
            since = saved
        if source is not None:
            if since is not None:
                raise UsageError("--since 和 --since-file 只能使用一项")
            exported = read_json(source, _Export, label="上下文快照")["data"]
            since = exported["token"]
            try:
                page = exported["context"]
                required = "checkpoint_id" if memory else "current_runs"
                if self.prefix + _tag(page) != since or required not in page:
                    raise UsageError("快照内容或查询范围不匹配，请重新获取快照")
                self.previous = _marks(page)
            except (TypeError, KeyError, AttributeError, RecursionError) as exc:
                raise UsageError("上下文快照格式错误") from exc
        if since != "start" and (
            not isinstance(since, str)
            or not since.startswith(self.prefix)
            or not re.fullmatch("[0-9a-f]{20}", since[len(self.prefix) :])
        ):
            raise UsageError("增量标识与项目、查询范围或预算不匹配，请用 start 重新获取快照")
        self.since = since
        envelope = {"kind": "snapshot", "token": self.prefix + "0" * 20, "context": {}}
        self.page_budget = budget - len(canonical_json(envelope)) + 2
        if self.page_budget < 1:
            raise UsageError("增量上下文字符预算不足，请提高 max_chars")

    def reply(self, page):
        token = self.prefix + _tag(page)
        if self.since == token:
            if baselines.touch(token) is None:
                baselines.put(token, {"owner": self.owner, "marks": _marks(page)})
            return {"kind": "unchanged", "token": token}
        old = self.previous
        if old is None and self.since != "start":
            record = baselines.get(self.since)
            if record is not None and record["owner"] == self.owner:
                old = record["marks"]
        new = _marks(page)
        baselines.put(token, {"owner": self.owner, "marks": new})
        snapshot = {"kind": "snapshot", "token": token, "context": page}
        if old is not None:
            delta = {"kind": "delta", "token": token, **_diff(old, new, page)}
            if self.memory:
                delta["base_token"] = self.since
            if len(canonical_json(delta)) < len(canonical_json(snapshot)):
                return delta
        return snapshot


def merge_memory(snapshot, reply):
    """Client-side merge for memory pages. A lost or altered base requires a snapshot."""
    error = UsageError("任务记忆基准丢失或不匹配，请用 start 获取完整快照")

    def validate(data):
        if not isinstance(data, dict) or data.get("kind") != "snapshot":
            raise error
        page, token = data.get("context"), data.get("token")
        if not isinstance(page, dict) or "checkpoint_id" not in page:
            raise error
        if not isinstance(token, str) or not re.fullmatch(r"1\.[0-9a-f]{20}\." + _tag(page), token):
            raise error
        return token

    if reply.get("kind") == "snapshot":
        validate(reply)
        return reply
    base = validate(snapshot)
    if reply.get("kind") == "unchanged" and reply.get("token") == base:
        return snapshot
    if reply.get("kind") != "delta" or reply.get("base_token") != base:
        raise error
    page = {**snapshot["context"], **reply.get("set", {})}
    for key in reply.get("unset", []):
        page.pop(key, None)
    result = {"kind": "snapshot", "token": reply.get("token"), "context": page}
    if validate(result).rsplit(".", 1)[0] != base.rsplit(".", 1)[0]:
        raise error
    return result
