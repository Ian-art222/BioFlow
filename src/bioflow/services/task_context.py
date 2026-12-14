"""Deterministic task hints and file selection for the optional task view."""

from __future__ import annotations

import re
from collections import Counter

from ..core.ids import canonical_json, json_digest

REASONS = ("recent", "downstream", "upstream", "task", "artifact", "checkpoint")


def _hints(task):
    # Only use saved task and next steps as literal labels, never query evidence.
    text = " ".join(
        [task.get("task", "")[:2000], *(step[:2000] for step in task.get("next_steps", [])[:5])]
    )[:2000].casefold()
    return text, {w.strip(".-") for w in re.findall(r"[a-z0-9_.-]+", text)}


def rank_key(task):
    # Deliberately exclude completion notes, evidence and checkpoint timestamps.
    text, _ = _hints(task)
    return json_digest([text, task.get("run_ids", []), task.get("artifact_ids", [])])


def _mentioned(name, text, words):
    return len(name) >= 2 and (
        name in words if name.isascii() and " " not in name else name in text
    )


class TaskFocus:
    def __init__(self, repo, task):
        pinned = set(task.get("run_ids", []))
        files = set(task.get("artifact_ids", []))
        linked = repo.context_artifact_runs(files)
        seeds = pinned | linked
        self.priorities = {child: 1 for _, child in repo.adjacent_edges(seeds, upstream=False)}
        self.priorities.update(
            {parent: 2 for parent, _ in repo.adjacent_edges(seeds, upstream=True)}
        )
        self.priorities.update(dict.fromkeys(linked, 4))
        self.priorities.update(dict.fromkeys(pinned, 5))
        self.text, self.words = _hints(task)

    def priority(self, run):
        rank = self.priorities.get(run["id"], 0)
        name = run["logical_name"].strip().casefold()
        if _mentioned(name, self.text, self.words):
            rank = max(rank, 3)
        return rank


def reason(score, query):
    return REASONS[score[0]] if score[0] else ("query" if query else "recent")


def prepare(payload, candidates, task, query):
    """Reserve room for run identities, warnings and one high-priority file."""
    payload["project_summary"].pop("modules", None)
    positions = {}
    for pos, (row, (score, _, rid)) in enumerate(
        zip(payload["current_runs"], candidates, strict=True)
    ):
        positions[rid] = pos
        row["relevance"] = reason(score, query)
        row.pop("node_id")
        row.pop("method")
    if task:
        cp = payload["checkpoint"]
        payload["checkpoint"] = {"id": cp["id"], "task": cp["task"][:140]}
        if len(cp["task"]) > 140:
            payload["checkpoint"]["task"] = cp["task"][:139] + "…"
    preferred = set(task.get("artifact_ids", []))
    text, words = _hints(task)
    terms = query.casefold().split()
    counts = Counter()
    ranked = []
    for section in ("unavailable_artifacts", "current_artifacts"):
        for row in payload[section]:
            owner = row.get("referenced_by_run_id", row["producing_run_id"])
            path = row["relpath"].casefold()
            priority = (
                row["artifact_id"] not in preferred,
                not (terms and all(t in path for t in terms)),
                not _mentioned(path.rsplit("/", 1)[-1], text, words),
                section == "current_artifacts",
                counts[owner],
                positions[owner],
            )
            ranked.append((priority, section, row, owner))
            counts[owner] += 1
        payload[section] = []
    ranked.sort(key=lambda x: x[0])
    if ranked:
        _, section, row, _ = ranked[0]
        payload[section].append(row)
    if len(ranked) > 1:
        payload["files_omitted"] = len(ranked)
    return ranked


def fill(payload, ranked, budget):
    """Fill the exact remaining character budget without re-encoding every prefix."""
    if not ranked or (len(ranked) == 1 and payload[ranked[0][1]]):
        return
    kept = {r["run_id"] for r in payload["current_runs"]}
    payload["files_omitted"] = len(ranked)
    # If even the marker cannot fit, retain the ordinary truncation warning.
    remaining = budget - len(canonical_json(payload))
    if remaining < 0:
        payload.pop("files_omitted")
        return
    for pos, (_, key, row, owner) in enumerate(ranked):
        if pos == 0 and payload[key]:
            payload["files_omitted"] -= 1
            continue
        if owner not in kept:
            continue
        cost = len(canonical_json(row)) + bool(payload[key])
        if cost <= remaining:
            payload[key].append(row)
            payload["files_omitted"] -= 1
            remaining -= cost
    if not payload["files_omitted"]:
        payload.pop("files_omitted")
    else:
        payload["truncated"] = True


def select_detail(query, checkpoint):
    """Infer the cheapest useful projection without turning task text into a search."""
    task = checkpoint["task"] if checkpoint else {}
    for text in (query.casefold(), _hints(task)[0]):
        if not text:
            continue
        if re.search(r"策略|来源|溯源|完整上下文|\b(?:polic(?:y|ies)|sources?|provenance)\b", text):
            return "full"
        if re.search(r"参数|配置|\b(?:params?|parameters?|config)\b", text):
            return "compact"
        if re.search(
            r"文件|产物|成果|路径|缺失|可用性|\b(?:files?|paths?|outputs?|artifacts?|missing)\b|/|\.\w{1,10}\b",
            text,
        ):
            return "summary"
        if re.search(r"列表|列出|版本|概览|运行清单|\b(?:versions?|list|overview|ids?)\b", text):
            return "index"
    return "task" if checkpoint else "index"
