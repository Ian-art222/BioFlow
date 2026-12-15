"""State transition rules.

Keeping these in one place is what makes CLI and MCP behave identically:
both interfaces call the same guards, and no interface can "just set a status".
"""

from __future__ import annotations

from .errors import ConflictError, ValidationFailure
from .models import ExecutionStatus, Validity

EXECUTION_TRANSITIONS: dict[str, set[str]] = {
    ExecutionStatus.REGISTERED.value: {
        ExecutionStatus.RUNNING.value,
        ExecutionStatus.SUCCEEDED.value,
        ExecutionStatus.FAILED.value,
        ExecutionStatus.INTERRUPTED.value,
        ExecutionStatus.UNKNOWN.value,
    },
    ExecutionStatus.RUNNING.value: {
        ExecutionStatus.SUCCEEDED.value,
        ExecutionStatus.FAILED.value,
        ExecutionStatus.INTERRUPTED.value,
        ExecutionStatus.UNKNOWN.value,
    },
    # terminal execution states never change; a corrected analysis is a new run
    ExecutionStatus.SUCCEEDED.value: set(),
    ExecutionStatus.FAILED.value: set(),
    ExecutionStatus.INTERRUPTED.value: set(),
    ExecutionStatus.UNKNOWN.value: {
        ExecutionStatus.SUCCEEDED.value,
        ExecutionStatus.FAILED.value,
        ExecutionStatus.INTERRUPTED.value,
    },
}

VALIDITY_TRANSITIONS: dict[str, set[str]] = {
    Validity.UNKNOWN.value: {Validity.VALID.value, Validity.INVALIDATED.value},
    Validity.VALID.value: {Validity.INVALIDATED.value},
    # invalidation is not reversible: a fix is a new run version
    Validity.INVALIDATED.value: set(),
}


TERMINAL_EXECUTION = {
    ExecutionStatus.SUCCEEDED.value,
    ExecutionStatus.FAILED.value,
    ExecutionStatus.INTERRUPTED.value,
}


def ensure_execution_transition(current: str, target: str, run_id: str) -> None:
    if current == target and current not in TERMINAL_EXECUTION:
        return  # idempotent re-registration of a non-terminal state
    allowed = EXECUTION_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise ConflictError(
            f"运行状态不能从 {current} 变为 {target}",
            details={"run_id": run_id, "current": current, "target": target},
            recovery_hint="已完成的运行不可覆写；如需修正请创建新版本",
        )


def ensure_exit_code_consistent(status: str, exit_code: int | None) -> None:
    if exit_code is None:
        return
    if (status == ExecutionStatus.SUCCEEDED and exit_code != 0) or (
        status == ExecutionStatus.FAILED and exit_code == 0
    ):
        raise ValidationFailure(
            "运行结束状态与退出码不一致",
            details={"execution_status": status, "exit_code": exit_code},
        )


def ensure_validity_transition(current: str, target: str, run_id: str) -> None:
    if current == target:
        return
    if target not in VALIDITY_TRANSITIONS.get(current, set()):
        raise ConflictError(
            f"有效性状态不能从 {current} 变为 {target}",
            details={"run_id": run_id, "current": current, "target": target},
            recovery_hint="失效不可直接恢复为有效；修复方法应登记为新运行版本",
        )


def branch_accept_blockers(runs: list[dict]) -> list[dict]:
    """Return the runs that prevent accepting a branch (empty list = ok)."""
    blockers = []
    for run in runs:
        reasons = []
        if run["execution_status"] != ExecutionStatus.SUCCEEDED.value:
            reasons.append(f"execution_status={run['execution_status']}")
        if run["validity"] != Validity.VALID.value:
            reasons.append(f"validity={run['validity']}")
        if reasons:
            blockers.append({"run_id": run["id"], "reasons": reasons})
    return blockers


def _search_blockers(run: dict) -> list[str]:
    search = []
    if run["execution_status"] != "succeeded":
        search.append("execution_not_succeeded")
    if run["validity"] != "valid":
        search.append("validity_" + run["validity"])
    if run["review_status"] == "rejected":
        search.append("review_rejected")
    exit_code = run.get("evidence", {}).get("exit_code")
    if exit_code not in (None, 0):
        search.append("nonzero_exit_code")
    return search


def is_usable(run: dict) -> bool:
    """Legacy default-context filter. Does not certify files or formal evidence."""
    return not _search_blockers(run)


def run_eligibility(
    run: dict,
    *,
    scope: str = "index",
    has_output: bool = False,
    issues: tuple[str, ...] = (),
    evidence_issues: tuple[str, ...] = (),
) -> dict:
    """Project historical facts into use-specific decisions without changing a run."""
    if scope not in {"index", "direct", "dependencies"}:
        raise ValueError("unknown eligibility scope")
    search = _search_blockers(run)
    exit_code = run.get("evidence", {}).get("exit_code")
    reuse = search.copy()
    if run["validation_status"] == "failed":
        reuse.append("validation_failed")
    elif run["validation_status"] not in ("unverified", "passed"):
        reuse.append("validation_unknown")
    if run["review_status"] not in ("exploratory", "accepted", "rejected"):
        reuse.append("review_unknown")
    if exit_code is None:
        reuse.append("missing_exit_code")
    if not run.get("input_complete"):
        reuse.append("inputs_unknown")
    if scope == "index":
        reuse.append("files_unchecked")
    elif scope == "direct":
        reuse.append("dependencies_unchecked")
    reuse.extend(issues)

    formal = reuse.copy()
    if run["validation_status"] not in ("failed", "passed"):
        formal.append("validation_unverified")
    if run["review_status"] not in ("accepted", "rejected"):
        formal.append("review_" + run["review_status"])
    if not has_output and scope != "index":
        formal.append("missing_output")
    formal.extend(evidence_issues)
    return {
        "scope": scope,
        "exploratory": run["review_status"] == "exploratory",
        "searchable": not search,
        "reusable": not reuse,
        "formal_evidence": not formal,
        "reasons": {
            "searchable": search,
            "reusable": list(dict.fromkeys(reuse)),
            "formal_evidence": list(dict.fromkeys(formal)),
        },
    }
