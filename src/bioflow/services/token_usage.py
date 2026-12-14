"""Read reported model usage only. Never infer usage from response length."""

from __future__ import annotations

import json
import os
import stat
from collections import Counter
from itertools import chain
from pathlib import Path

from ..core.errors import SafetyError, UsageError
from ..core.ids import json_digest
from .local_json import MAX_JSON


def _file_rows(path: Path):
    if path.suffix.lower() not in {".json", ".jsonl"}:
        raise UsageError("请指定 JSON 或 JSONL 用量回执")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            meta = os.fstat(fd)
            lines = path.suffix.lower() == ".jsonl"
            limit = 16 * MAX_JSON if lines else MAX_JSON
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > limit:
                raise SafetyError("请使用普通文件，JSON 上限 16 MiB，JSONL 上限 256 MiB")
            if lines:
                consumed = 0
                while line := handle.readline(MAX_JSON + 1):
                    consumed += len(line)
                    if consumed > limit or len(line) > MAX_JSON:
                        raise SafetyError("用量文件或单条回执过大")
                    if line.strip():
                        yield json.loads(line)
            else:
                raw = handle.read(MAX_JSON + 1)
                if len(raw) > MAX_JSON:
                    raise SafetyError("用量文件过大")
                value = json.loads(raw)
                yield from value if isinstance(value, list) else [value]
    except (OSError, ValueError, RecursionError):
        raise UsageError("用量文件不可读或 JSON 格式有误") from None


def _count(value):
    if type(value) is not int or value < 0:
        raise UsageError("Token 用量必须是非负整数")
    return value


def _detail(usage, flat, group, nested):
    details = usage.get(group) or {}
    if not isinstance(details, dict):
        raise UsageError("Token 明细格式错误")
    value = usage.get(flat, details.get(nested))
    return None if value is None else _count(value)


def _counts(usage):
    if not isinstance(usage, dict):
        raise UsageError("缺少有效的 usage 回执")
    inp = _count(usage.get("input_tokens", usage.get("prompt_tokens")))
    out = _count(usage.get("output_tokens", usage.get("completion_tokens")))
    # Messages API reports uncached input and the two cache categories separately.
    if "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage:
        read = _count(usage.get("cache_read_input_tokens", 0))
        inp += read + _count(usage.get("cache_creation_input_tokens", 0))
        usage = {**usage, "cached_input_tokens": read}
    total = _count(usage.get("total_tokens", inp + out))
    if total != inp + out:
        raise UsageError("总 Token 与输入输出合计不一致")
    chat = "prompt_tokens" in usage
    cached = _detail(
        usage,
        "cached_input_tokens",
        "prompt_tokens_details" if chat else "input_tokens_details",
        "cached_tokens",
    )
    reasoning = _detail(
        usage,
        "reasoning_output_tokens",
        "completion_tokens_details" if chat else "output_tokens_details",
        "reasoning_tokens",
    )
    if (cached or 0) > inp or (reasoning or 0) > out:
        raise UsageError("缓存或推理 Token 超过所属总量")
    result = {"input_tokens": inp, "output_tokens": out, "total_tokens": total}
    if cached is not None:
        result.update(cached_input_tokens=cached, cached_reports=1)
    if reasoning is not None:
        result.update(reasoning_tokens=reasoning, reasoning_reports=1)
    return result


def _coverage(counts, samples):
    result = dict(counts)
    if counts.get("cached_reports") == samples:
        result["uncached_input_tokens"] = counts["input_tokens"] - counts["cached_input_tokens"]
    return result


CODEX_USAGE = "thread/tokenUsage/updated"


def _codex_notification(row):
    """Read only the cumulative counters from a Codex app-server notification."""
    try:
        params = row["params"]
        thread = params["threadId"]
        data = params["tokenUsage"]["total"]
        if (
            not isinstance(thread, str)
            or not thread.strip()
            or len(thread) > 256
            or not isinstance(data, dict)
        ):
            raise ValueError
        counts = {
            "input_tokens": data["inputTokens"],
            "output_tokens": data["outputTokens"],
            "total_tokens": data["totalTokens"],
            "cached_input_tokens": data.get("cachedInputTokens"),
            "reasoning_output_tokens": data.get("reasoningOutputTokens"),
        }
    except (KeyError, TypeError, ValueError):
        raise UsageError("Codex 用量通知缺少有效的线程标识或累计计数") from None
    return json_digest(thread), {
        "type": "event_msg",
        "payload": {"type": "token_count", "info": {"total_token_usage": counts}},
    }


def summarize(rows, *, require_ids=False):
    seen = {}
    totals = Counter()
    models = {}
    requests = duplicates = unidentified = samples = 0
    cumulative = None
    origin = None
    for row in rows:
        if not isinstance(row, dict):
            raise UsageError("用量回执必须是 JSON 对象")
        thread = None
        if row.get("method") == CODEX_USAGE:
            thread, row = _codex_notification(row)
        if row.get("type") == "event_msg":
            payload = row.get("payload")
            if not isinstance(payload, dict) or payload.get("type") != "token_count":
                continue
            info = payload.get("info")
            if info is None:
                continue
            if require_ids or requests or not isinstance(info, dict):
                raise UsageError("累计用量仅支持单一会话文件，不能混入逐请求回执")
            if cumulative and thread != origin:
                raise UsageError("不能混合不同来源或线程的累计回执")
            origin = thread
            counts = _counts(info.get("total_token_usage"))
            if cumulative and any(counts.get(k, -1) < v for k, v in cumulative.items()):
                raise UsageError("检测到累计用量回退，不能合并不同会话")
            cumulative = counts
            samples += 1
            continue
        if row.get("type") == "response.completed":
            row = row.get("response")
        if not isinstance(row, dict):
            raise UsageError("用量响应格式错误")
        if "usage" not in row and "input_tokens" not in row and "prompt_tokens" not in row:
            if row.get("type") and not require_ids:
                continue
            raise UsageError("未找到 Token 回执")
        if cumulative is not None:
            raise UsageError("不能混合累计和逐请求用量")
        counts = _counts(row.get("usage", row))
        model = row.get("model", "unknown")
        identifier = row.get("id")
        if not isinstance(model, str) or not model or len(model) > 160:
            raise UsageError("模型名称无效")
        if identifier is None and not require_ids:
            unidentified += 1
        elif not isinstance(identifier, str) or not identifier.strip():
            raise UsageError("检查点用量需提供请求 id")
        elif identifier in seen:
            if seen[identifier] != (model, counts):
                raise UsageError("同一请求 ID 的用量不一致")
            duplicates += 1
            continue
        else:
            seen[identifier] = (model, counts)
        totals.update(counts)
        models.setdefault(model, Counter()).update(counts, requests=1)
        requests += 1
    if cumulative is not None:
        return {
            "source": "cumulative",
            "samples": samples,
            "requests": None,
            **_coverage(cumulative, 1),
        }
    if not requests:
        raise UsageError("没有可统计的模型用量回执")
    return {
        "source": "usage",
        "requests": requests,
        "duplicates": duplicates,
        "without_id": unidentified,
        **_coverage(totals, requests),
        "by_model": {name: _coverage(c, c["requests"]) for name, c in models.items()},
    }


def report(session, *, file=None, session_key=None, module_id=None, branch_id=None):
    if (file is None) == (session_key is None):
        raise UsageError("请指定 --file 或 --session-key 中的一项")
    if file is not None:
        return summarize(_file_rows(file))
    if not session_key.strip():
        raise UsageError("请指定非空会话键")
    records = session.repo.checkpoint_usage(session_key.strip(), module_id, branch_id)
    hooks = _hook_rows(session, session_key.strip()) if not (module_id or branch_id) else iter(())
    last = next(hooks, None)
    if not last:
        return summarize(records, require_ids=True)
    if "cumulative" in last:
        if next(records, None) is not None:
            raise UsageError("不能混合累计和逐请求用量")
        return {**last["cumulative"], "samples": 1 + sum(1 for _ in hooks)}
    return summarize(chain([last], hooks, (_receipt(r) for r in records)), require_ids=True)


def _receipt(row):
    if not isinstance(row, dict):
        raise UsageError("用量回执必须是 JSON 对象")
    if row.get("type") == "response.completed":
        row = row.get("response")
    if not isinstance(row, dict) or not isinstance(row.get("usage", row), dict):
        raise UsageError("缺少有效的 usage 回执")
    result = summarize([row], require_ids=True)
    model = next(iter(result["by_model"]))
    usage = {
        k: result[k]
        for k in ("input_tokens", "output_tokens", "cached_input_tokens")
        if k in result
    }
    if "reasoning_tokens" in result:
        usage["reasoning_output_tokens"] = result["reasoning_tokens"]
    return {"id": json_digest(row["id"]), "model": model, "usage": usage}


def _key(session_key):
    return "usage:" + json_digest(session_key)


def _hook_rows(session, session_key, *, limit=-1):
    for row in session.db.connection.execute(
        "SELECT payload_json FROM events WHERE target_type=? AND action='usage_received' "
        "ORDER BY rowid DESC LIMIT ?",
        (_key(session_key), limit),
    ):
        yield json.loads(row[0])


def check_checkpoint(session, session_key, row):
    """Prevent a later checkpoint from conflicting with a committed receipt."""
    entry = _receipt(row)
    key = _key(session_key)
    latest = next(_hook_rows(session, session_key, limit=1), None)
    if latest:
        if "cumulative" in latest:
            raise UsageError("不能混合累计和逐请求用量")
        prior = session.db.connection.execute(
            "SELECT payload_json FROM events WHERE target_type=? AND target_id=?",
            (key, entry["id"]),
        ).fetchone()
        if prior and json.loads(prior[0]) != entry:
            raise UsageError("同一请求 ID 的用量不一致")
    _check_saved(session, session_key, entry)


def _check_saved(session, session_key, entry):
    for saved in session.repo.checkpoint_usage(session_key):
        if "cumulative" in entry:
            raise UsageError("不能混合累计和逐请求用量")
        previous = _receipt(saved)
        if previous["id"] == entry["id"] and previous != entry:
            raise UsageError("同一请求 ID 的用量不一致")


def record(session, session_key, row):
    thread = None
    if row.get("method") == CODEX_USAGE:
        thread, row = _codex_notification(row)
    cumulative = row.get("type") == "event_msg"
    if cumulative:
        result = summarize([row])
        if result["source"] != "cumulative":
            raise UsageError("需要 token_count 累计回执")
        entry = {"cumulative": result}
        if thread:
            entry["thread_digest"] = thread
        identifier = json_digest(result)
    else:
        entry = _receipt(row)
        identifier = entry["id"]
    key = _key(session_key)

    # Usage events are append-only. Replays can skip the project write lock.
    # A miss must be checked again inside BEGIN IMMEDIATE for racing senders.
    def duplicate(conn):
        existing = conn.execute(
            "SELECT payload_json FROM events WHERE target_type=? AND target_id=? "
            "AND action='usage_received'",
            (key, identifier),
        ).fetchone()
        if existing and json.loads(existing[0]) != entry:
            raise UsageError("同一请求 ID 的用量不一致")
        return existing is not None

    if duplicate(session.db.connection):
        return {"recorded": False}
    with session.write(bump_revision=False) as tx:
        # Keep newest-first lookups bounded without requiring a schema migration.
        tx.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_usage_recent ON events(target_type) WHERE action='usage_received'"
        )
        if duplicate(tx.conn):
            return {"recorded": False}
        _check_saved(session, session_key, entry)
        last = next(_hook_rows(session, session_key, limit=1), None)
        if last:
            if cumulative != ("cumulative" in last):
                raise UsageError("逐请求和累计用量请使用不同会话键")
            if cumulative and thread != last.get("thread_digest"):
                raise UsageError("不同来源或线程的用量请使用不同会话键")
            if cumulative and any(
                result.get(k, -1) < v for k, v in last["cumulative"].items() if type(v) is int
            ):
                raise UsageError("累计用量回退，请使用新会话键")
        session.event(tx, "usage_received", target_type=key, target_id=identifier, payload=entry)
    return {"recorded": True}


def adaptive_budget(session, session_key, ceiling, *, checkpoint=None, scoped=False):
    """Reduce only automatic character ceilings, based on the last four receipts."""
    samples = []
    if session_key and not scoped:
        rows = list(_hook_rows(session, session_key.strip(), limit=5))
        if rows and "cumulative" in rows[0]:
            totals = [r["cumulative"]["total_tokens"] for r in rows]
            samples = [a - b for a, b in zip(totals, totals[1:], strict=False)] or totals
        else:
            samples = [_counts(r["usage"])["total_tokens"] for r in rows[:4]]
    if not samples and checkpoint:
        receipt = checkpoint["task"].get("evidence", {}).get("token_usage")
        if receipt:
            try:
                samples = [summarize([receipt], require_ids=True)["total_tokens"]]
            except UsageError:
                pass  # Old, arbitrary evidence must never block task recovery.
    if not samples:
        return ceiling
    recent = sum(samples) // len(samples)
    if recent < 8000:
        return ceiling
    reduced = ceiling // 2 if recent >= 16000 else ceiling * 3 // 4
    return min(ceiling, max(1000, reduced))
