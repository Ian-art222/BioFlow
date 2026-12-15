"""A bounded, read-only projection of a continuous task across checkpoints."""

from ..core.errors import ConflictError, UsageError
from ..core.ids import canonical_json, json_digest
from ..core.state_rules import is_usable
from . import decisions, task_identity
from .artifacts import artifact_availability, artifact_decision
from .context_delta import Refresh, memory_owner
from .eligibility import assess_runs

HISTORY_LIMIT = 8
REFERENCE_LIMIT = 12
HOOK_COMPLETION_TARGET = 2
ROW_LIMIT = 20


def _unique(values):
    return list(dict.fromkeys(v.strip() for v in values if v.strip()))


def _active(task):
    return set(_unique(task.get("open_errors", []) + task.get("next_steps", [])))


def rollup(previous, spec, current):
    """Keep a bounded synopsis of completed work preceding this checkpoint."""
    if not previous or (
        previous["module_id"],
        previous["branch_id"],
        task_identity.identity(previous["task"]),
    ) != (spec.module_id, spec.branch_id, task_identity.identity(current)):
        return None
    task = previous["task"]
    old = task.get("_rollup", {})
    recent = _unique(task.get("completed_steps", []))
    items = old.get("items", [])
    seen = set(items)
    # A reopened step cancels older completion evidence, not a later completion.
    active = _active(task) | set(_unique(spec.next_steps + spec.open_errors))
    combined = [v for v in _unique(recent + items) if v not in active]
    return {
        "checkpoints": old.get("checkpoints", 0) + 1,
        "repeated_steps": old.get("repeated_steps", 0) + sum(s in seen for s in recent),
        "items": [s for s in combined if len(s) <= 160][:24],
        "limited": old.get("limited", False)
        or len(combined) > 24
        or any(len(s) > 160 for s in recent),
    }


def _prior(repo, checkpoint, current, *, collapse=False):
    def scope(cp):
        task = cp["task"]
        owner = task.get("task_id") or cp["session_key"]
        return owner, cp["module_id"], cp["branch_id"], task_identity.identity(task)

    target = scope(checkpoint)
    seen = set(current)
    prior = []
    task = checkpoint["task"]
    known = set()
    reopened = set()
    for _ in range(HISTORY_LIMIT - 1):
        previous = checkpoint["supersedes_id"]
        if not previous:
            break
        checkpoint = repo.checkpoint(previous, include_context=True)
        if scope(checkpoint) != target:
            break
        older = checkpoint["task"]
        active = _active(older)
        seen.update(active)
        # Reuse the existing bounded walk. A different ordered reference list
        # ends the comparison, even if an older list later matches again.
        if collapse:
            collapse = all(
                task.get(key, []) == older.get(key, []) for key in ("run_ids", "artifact_ids")
            )
            reopened.update(active)
        for step in _unique(older.get("completed_steps", [])):
            if collapse and step not in reopened:
                known.add(step)
            if step not in seen:
                prior.append(step)
                seen.add(step)
    else:
        archive = checkpoint["task"].get("_rollup", {})
        if archive:
            archive = {**archive, "items": [v for v in archive["items"] if v not in seen]}
        return prior, bool(checkpoint["supersedes_id"]), archive, known
    return prior, False, {}, known


def _fresh_completions(known, completed):
    """Keep the original checklist if the latest results cannot stand alone."""
    fresh = [step for step in completed if step not in known]
    if len(fresh) >= HOOK_COMPLETION_TARGET and len(completed) - len(fresh) >= 2:
        return fresh
    return completed


def _live_rows(session, run_ids, artifact_ids):
    repo = session.repo
    page = repo.context_page(set(run_ids), params=False)
    by_id = repo.artifacts_by_id(set(artifact_ids))
    files = [(aid, by_id.get(aid)) for aid in artifact_ids]
    producers = {a["producing_run_id"] for _, a in files if a and a["producing_run_id"]}
    states = repo.context_states(set(run_ids) | producers)
    availability = {}
    checks = assess_runs(session, set(run_ids) | producers, availability=availability)

    def usable(rid):
        return rid in states and is_usable(states[rid]) and checks.get(rid, {}).get("reusable", False)

    runs = []
    for rid in run_ids:
        row = {"run_id": rid, "usable": usable(rid)}
        if rid in page:
            if not checks[rid]["reusable"]:
                row["review_reasons"] = checks[rid]["reasons"]["reusable"]
            row.update(
                {
                    k: page[rid][k]
                    for k in (
                        "version",
                        "execution_status",
                        "validation_status",
                        "validity",
                        "review_status",
                        "input_complete",
                    )
                }
            )
        else:
            row["missing"] = True
        runs.append(row)
    artifacts = []
    for aid, artifact in files:
        reason = "missing_record"
        if artifact:
            if aid not in availability:
                availability[aid] = artifact_availability(session.root, artifact)
            _, reason = availability[aid]
            producer = artifact["producing_run_id"]
            if reason is None and producer and (producer not in states or not is_usable(states[producer])):
                reason = "producer_unusable"
        row = {"artifact_id": aid, "available": reason is None}
        if reason:
            row["unavailable_reason"] = reason
        if artifact:
            row.update(artifact_decision(artifact, availability[aid], checks))
        else:
            row.update(integrity_verified=False, reusable=False)
        artifacts.append(row)

    def severity(row):
        if not row.get("usable", row.get("available")):
            return 0
        return 1 if row.get("review_reasons") else 2

    summary = {}
    risk = {}
    count = unchecked = 0
    for rows, key in ((runs, "run_id"), (artifacts, "artifact_id")):
        rows.sort(key=severity)
        for row in rows:
            if severity(row) == 2:
                break
            count += 1
            risk.setdefault(key, row[key])
            if row.get("missing") or row.get("unavailable_reason") == "missing_record":
                unchecked += 1
    if count:
        summary["risk"] = {**risk, "count": count}
    if count or max(len(runs), len(artifacts)) > REFERENCE_LIMIT:
        summary.update(unchecked=unchecked, lookup="bioflow checkpoint show --id <checkpoint_id>")
    return runs[:REFERENCE_LIMIT], artifacts[:REFERENCE_LIMIT], summary


def _version_rows(runs):
    """Share only identical live status fields, keeping version and usability local."""
    if len({row.get("version") for row in runs}) < 2:
        return runs
    first = {}
    packed = []
    for row in runs:
        if row.get("missing"):
            packed.append(row)
            continue
        local = {key: row[key] for key in ("run_id", "version", "usable")}
        state = canonical_json({k: v for k, v in row.items() if k not in local})
        if state not in first:
            first[state] = len(packed)
            packed.append(dict(row))
        else:
            # Rows are emitted as a prefix. A reference can only point back
            # to an earlier full row in this same payload, never to history.
            source = first[state]
            key = packed[source].setdefault("state_id", f"s{source + 1}")
            packed.append({**local, "state_ref": key})
    return packed


def _current_page(base, values, priority, limit, *, completions):
    """Price a complete current handoff without expanding any history."""
    page = dict(base)
    omitted = dict(base["omitted"])
    for key in (*priority, "completed_steps"):
        rows = values[key][:completions] if key == "completed_steps" else values[key]
        if not rows:
            continue
        # Reject large inputs before copying or encoding any unbounded text.
        if len(rows) > ROW_LIMIT or any(isinstance(v, str) and len(v) > limit for v in rows):
            return None
        page[key] = rows
        omitted[key] -= len(rows)
        if not omitted[key]:
            del omitted[key]
    if any(key in omitted for key in priority):
        return None
    if omitted:
        page["omitted"] = omitted
        page["truncated"] = True
    else:
        page.pop("omitted")
    return page if len(canonical_json(page)) <= limit else None


def project(
    session,
    checkpoint,
    *,
    budget,
    since,
    scope,
    revision,
    since_file=None,
    compare_session=None,
    compact_runs=False,
    recovery_limit=None,
):
    if budget < 1:
        raise UsageError("任务记忆需要正数字符预算")
    task = checkpoint["task"]
    refresh = None
    if since is not None or since_file is not None:
        owner = memory_owner(session.project_id, *scope, task)
        key = json_digest(["memory-v2", owner, compact_runs])
        if compare_session:
            key = json_digest([key, compare_session])
        refresh = Refresh(
            key,
            budget,
            since,
            since_file,
            memory=True,
            checkpoint=checkpoint,
            owner=owner,
        )
        budget = refresh.page_budget
    run_ids = list(dict.fromkeys(task.get("run_ids", [])))
    artifact_ids = list(dict.fromkeys(task.get("artifact_ids", [])))
    runs, artifacts, scan = _live_rows(session, run_ids, artifact_ids)
    active = _active(task)
    completed = [v for v in _unique(task.get("completed_steps", [])) if v not in active]
    errors = _unique(task.get("open_errors", []))
    next_steps = _unique(task.get("next_steps", []))
    prior, limited, archive, known = _prior(
        session.repo,
        checkpoint,
        completed + errors + next_steps,
        collapse=compact_runs and not compare_session and len(completed) >= 4,
    )
    # Only the native hook may use the grouped representation. Compare all
    # visible status fields, including usable and version, after live checks.
    shared = None
    if compact_runs and len(runs) > 1 and not any(r.get("missing") for r in runs):
        states = [{k: v for k, v in row.items() if k != "run_id"} for row in runs]
        if all(state == states[0] for state in states):
            shared = states[0]
    if compact_runs and not shared:
        runs = _version_rows(runs)
    run_key = "run_ids" if shared else "runs"
    values = {
        "open_errors": errors,
        run_key: [r["run_id"] for r in runs] if shared else runs,
        "next_steps": next_steps,
        "artifacts": artifacts,
        "completed_steps": completed,
        "prior_completed": prior,
    }
    if archive:
        values["archived_completed"] = archive["items"]
    overlap = None
    if compare_session:
        other = session.repo.latest_checkpoint(
            compare_session,
            module_id=checkpoint["module_id"],
            branch_id=checkpoint["branch_id"],
            include_context=True,
        )
        if (
            not other
            or other["module_id"] != checkpoint["module_id"]
            or other["branch_id"] != checkpoint["branch_id"]
            or task_identity.identity(other["task"]) != task_identity.identity(task)
        ):
            raise UsageError("比较需指定同一任务、模块与分支的会话")
        known = set(_unique(other["task"].get("completed_steps", [])))
        known.update(other["task"].get("_rollup", {}).get("items", []))
        known.difference_update(_active(other["task"]))
        overlap = 0
        for key in ("completed_steps", "prior_completed", "archived_completed"):
            if key in values:
                overlap += sum(v in known for v in values[key])
                values[key] = [v for v in values[key] if v not in known]
    remaining = {key: len(rows) for key, rows in values.items()}
    if compact_runs and not compare_session:
        # Count the folded entries as omitted. Do not surface them again in
        # prior_completed or in the archive, or alter CLI/MCP comparison data.
        values["completed_steps"] = _fresh_completions(known, completed)
    remaining[run_key] = len(run_ids)
    remaining["artifacts"] = len(artifact_ids)
    clipped = False

    def clip(text):
        nonlocal clipped
        if len(text) > 160:
            clipped = True
            return text[:159] + "…"
        return text

    result = {
        "checkpoint_id": checkpoint["id"],
        "task": clip(task["task"]),
        **task_identity.fields(task),
        **decisions.handoff(session, task),
        **scan,
        "status": "unconfirmed",
        "truncated": False,
        "omitted": remaining,
        **{key: [] for key in values},
    }
    if "decision" in result:
        choice = result["decision"]
        choice["reason"] = clip(choice["reason"])
        if clipped:
            result.setdefault("lookup", "bioflow decision show --task-id <task_id>")
    if shared:
        result["shared_run_state"] = shared
    if overlap is not None:
        result["overlap"] = overlap
    if archive:
        result["archive"] = (
            {"checkpoints": archive["checkpoints"]}
            if compact_runs
            else {k: v for k, v in archive.items() if k != "items"}
        )
    if limited:
        result["history_limited"] = True
    if checkpoint["module_id"]:
        result["module_id"] = checkpoint["module_id"]
    if checkpoint["branch_id"]:
        result["branch_id"] = checkpoint["branch_id"]
        result["branch_status"] = session.repo.branch(checkpoint["branch_id"])["status"]
    if compact_runs:
        # The native hook is free of the CLI/MCP fixed-array contract. Reserve
        # the omission counts, but pay list/key overhead only on first use.
        result["omitted"] = {k: n for k, n in remaining.items() if n}
        for key in values:
            result.pop(key)
    # Only an automatic native hook may trade a small overrun of its adaptive
    # target for avoiding another request. Explicit and policy caps are hard.
    automatic = recovery_limit is not None and recovery_limit > budget
    long_list = (
        compact_runs
        and len(completed) > ROW_LIMIT
        and len(values["completed_steps"]) > 2 * HOOK_COMPLETION_TARGET
    )
    base = dict(result) if automatic or long_list else None
    space = budget - len(canonical_json(result))
    if space < 0:
        raise UsageError("字符预算不足以保留任务身份和省略计数，请提高 max_chars")

    # Track clipped active fields until all current references have had a turn.
    # Spare room can pay for a complete instruction before any historical text.
    pending = []

    def append(key, value):
        nonlocal space
        if isinstance(value, str) and key != "run_ids":
            if (
                compact_runs
                and len(value) > 160
                and (
                    key in ("next_steps", "open_errors")
                    or (
                        key == "completed_steps"
                        and len(result.get(key, [])) < HOOK_COMPLETION_TARGET
                    )
                )
            ):
                pending.append((key, len(result.get(key, [])), value))
                value = value[:159] + "…"
            else:
                value = clip(value)
        cost = len(canonical_json(value))
        if key not in result:
            cost += len(canonical_json(key)) + 4  # comma, colon and two brackets
        else:
            cost += bool(result[key])
        if compact_runs and remaining[key] == 1:
            # The last item removes the corresponding ,"key":1 in omitted.
            cost -= len(canonical_json(key)) + 3
        if cost <= space:
            result.setdefault(key, []).append(value)
            remaining[key] -= 1
            space -= cost

    # Reserve a place for each current category before filling with more history.
    order = ("next_steps", run_key) if compact_runs else (run_key, "next_steps")
    priority = ("open_errors", *order, "artifacts")
    if "risk" in scan:
        urgent = [key for key, field in ((run_key, "run_id"), ("artifacts", "artifact_id"))
                  if field in scan["risk"]]
        priority = tuple(dict.fromkeys(["open_errors", *urgent, *order, "artifacts"]))
    for key in priority:
        if values[key]:
            append(key, values[key][0])
    for key in priority:
        for index, row in enumerate(values[key][1:ROW_LIMIT], start=1):
            # Never promote a later step or reference if its predecessor was omitted.
            if len(result.get(key, [])) != index:
                break
            append(key, row)

    def restore_pending():
        nonlocal space, clipped
        for key, index, original in pending:
            if index >= len(result.get(key, [])):
                continue
            prefix = result[key][index]
            if len(original) <= space + len(canonical_json(prefix)):
                extra = len(canonical_json(original)) - len(canonical_json(prefix))
                if extra <= space:
                    result[key][index] = original
                    space -= extra
                    continue
            clipped = True

        pending.clear()

    # Never let a completion replace the tail of a blocker or the current step.
    restore_pending()
    current = values["completed_steps"]
    for index, row in enumerate(current[:ROW_LIMIT]):
        if compact_runs and len(result.get("completed_steps", [])) != index:
            break
        append("completed_steps", row)
        if pending:
            restore_pending()
    # Avoid adding stale results when the current handoff already has context.
    history = max(0, HOOK_COMPLETION_TARGET - len(current)) if compact_runs else None
    for key in ("prior_completed", "archived_completed"):
        rows = values.get(key, [])[:ROW_LIMIT]
        for row in rows[:history]:
            append(key, row)
        if history is not None:
            history = max(0, history - len(rows))
    result["omitted"] = {k: n for k, n in remaining.items() if n}
    result["truncated"] = clipped or bool(result["omitted"])
    if not result["omitted"]:
        result.pop("omitted")
    if shared and not result.get("run_ids"):
        result.pop("shared_run_state")
    limit = min(recovery_limit, budget + budget // 2) if automatic else budget
    if automatic and (
        any(result.get(key, []) != values[key] for key in priority)
        or result.get("completed_steps", [])[:HOOK_COMPLETION_TARGET]
        != current[:HOOK_COMPLETION_TARGET]
    ):
        base["truncated"] = base["task"] != task["task"]
        # The next completion may qualify the first (scope, direction, etc.).
        # Prefer the pair, without sacrificing a usable single-result handoff.
        for count in range(min(HOOK_COMPLETION_TARGET, max(1, len(current))), 0, -1):
            page = _current_page(base, values, priority, limit, completions=count)
            if page is not None:
                result = page
                break
    # A cumulative list can exceed the row window after references change.
    # Keep both ends distinct. The tail must fit intact alongside all live
    # references, blockers, steps and the full leading pair.
    if long_list and len(result.get("completed_steps", [])) < len(current):
        tail = current[-HOOK_COMPLETION_TARGET:]
        if all(len(item) <= limit for item in tail):
            page = _current_page(base, values, priority, limit, completions=HOOK_COMPLETION_TARGET)
            if page:
                page["completed_tail"] = tail
                page["omitted"]["completed_steps"] -= len(tail)
                if len(canonical_json(page)) <= limit:
                    result = page
    if session.revision != revision:
        raise ConflictError("恢复期间项目已变化，请重新读取")
    return refresh.reply(result) if refresh else result
