"""Error taxonomy shared by CLI, MCP and services.

Exit codes follow the contract in TDD section 10:

    0 success, 2 usage, 3 not found, 4 state conflict,
    5 safety/permission, 6 IO/database, 7 validation failure
"""

from __future__ import annotations

from typing import Any

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_FOUND = 3
EXIT_CONFLICT = 4
EXIT_SAFETY = 5
EXIT_IO = 6
EXIT_VALIDATION = 7


class BioFlowError(Exception):
    """Base class for all expected, user-facing failures."""

    code = "bioflow_error"
    exit_code = EXIT_IO

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        recovery_hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}
        self.recovery_hint = recovery_hint

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "details": self.details,
            "recovery_hint": self.recovery_hint,
        }

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message


class UsageError(BioFlowError):
    """Invalid command line / tool arguments."""

    code = "usage_error"
    exit_code = EXIT_USAGE


class NotFoundError(BioFlowError):
    """Project or addressed object does not exist."""

    code = "not_found"
    exit_code = EXIT_NOT_FOUND


class ConflictError(BioFlowError):
    """Requested change conflicts with current state (revision, lock, status)."""

    code = "state_conflict"
    exit_code = EXIT_CONFLICT


class SafetyError(BioFlowError):
    """A safety rule refused the operation (paths, protection, ownership)."""

    code = "safety_refused"
    exit_code = EXIT_SAFETY


class StorageError(BioFlowError):
    """Database or filesystem failure."""

    code = "storage_error"
    exit_code = EXIT_IO


class ValidationFailure(BioFlowError):
    """Schema or policy validation failure."""

    code = "validation_failed"
    exit_code = EXIT_VALIDATION


class NotImplementedInVersion(BioFlowError):
    """Feature intentionally out of scope for this release (never faked)."""

    code = "not_implemented_in_version"
    exit_code = EXIT_VALIDATION
