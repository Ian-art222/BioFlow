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


def is_usable(run: dict) -> bool:
    """Usable in the default context: succeeded + valid + not rejected."""
    return (
        run["execution_status"] == ExecutionStatus.SUCCEEDED.value
        and run["validity"] == Validity.VALID.value
        and run["review_status"] != "rejected"
        and run["evidence"].get("exit_code") in (None, 0)
    )
