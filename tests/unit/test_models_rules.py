from __future__ import annotations

import pytest
from pydantic import ValidationError

from bioflow.core.errors import ConflictError
from bioflow.core.models import FinishSpec, RunSpec
from bioflow.core.state_rules import ensure_execution_transition, ensure_validity_transition


def test_spec_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        RunSpec(method="x", unknown_field=1)


def test_command_must_be_argv() -> None:
    with pytest.raises(ValidationError):
        RunSpec(command=[])
    with pytest.raises(ValidationError):
        RunSpec(command=["Rscript", ""])


def test_finish_status_restricted() -> None:
    with pytest.raises(ValidationError):
        FinishSpec(execution_status="done")


def test_execution_transitions() -> None:
    ensure_execution_transition("registered", "succeeded", "r")
    ensure_execution_transition("running", "failed", "r")
    with pytest.raises(ConflictError):
        ensure_execution_transition("succeeded", "registered", "r")
    with pytest.raises(ConflictError):
        ensure_execution_transition("failed", "succeeded", "r")
    # a finished run cannot be "finished again" with the same status either
    with pytest.raises(ConflictError):
        ensure_execution_transition("succeeded", "succeeded", "r")
    ensure_execution_transition("running", "running", "r")


def test_validity_not_reversible() -> None:
    ensure_validity_transition("valid", "invalidated", "r")
    with pytest.raises(ConflictError):
        ensure_validity_transition("invalidated", "valid", "r")
