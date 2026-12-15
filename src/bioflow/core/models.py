"""Domain models.

Two families live here:

* **Specs** - things a user or an AI client submits (``run.json``, ``finish.json`` ...).
  They are validated strictly so that typos never silently become "unknown data".
* **Records** - what is stored in SQLite and returned by services.

Status vocabularies are intentionally separated (execution vs validation vs review
vs validity) so that "the command exited with 0" can never be mistaken for
"the scientific conclusion is correct".
"""

from __future__ import annotations

import enum
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator


# --------------------------------------------------------------------------- #
# Status vocabularies (TDD 5.2)
# --------------------------------------------------------------------------- #
class ExecutionStatus(str, enum.Enum):
    REGISTERED = "registered"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    UNKNOWN = "unknown"


class ValidationStatus(str, enum.Enum):
    UNVERIFIED = "unverified"
    PASSED = "passed"
    FAILED = "failed"


class ReviewStatus(str, enum.Enum):
    EXPLORATORY = "exploratory"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class Validity(str, enum.Enum):
    VALID = "valid"
    INVALIDATED = "invalidated"
    UNKNOWN = "unknown"


class StorageStatus(str, enum.Enum):
    PRESENT = "present"
    MISSING = "missing"
    ARCHIVED = "archived"
    PURGED = "purged"
    UNKNOWN = "unknown"


class BranchStatus(str, enum.Enum):
    EXPLORATORY = "exploratory"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class PlanStatus(str, enum.Enum):
    PREPARED = "prepared"
    APPLYING = "applying"
    APPLIED = "applied"
    PARTIAL = "partial"
    FAILED = "failed"
    EXPIRED = "expired"


class FileOpPhase(str, enum.Enum):
    PENDING = "pending"
    MOVED = "moved"
    RESTORED = "restored"
    FAILED = "failed"


class ArtifactKind(str, enum.Enum):
    OUTPUT = "output"
    SCRIPT = "script"
    EVIDENCE = "evidence"
    INPUT = "input"
    FIGURE = "figure"
    TABLE = "table"


class Ownership(str, enum.Enum):
    OWNED = "owned"
    SHARED = "shared"
    EXTERNAL = "external"
    UNKNOWN = "unknown"


# --------------------------------------------------------------------------- #
# Specs
# --------------------------------------------------------------------------- #
class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class InputRef(Spec):
    """One input of a run: an upstream run (preferred) and/or a concrete artifact."""

    run_id: str | None = None
    artifact_id: str | None = None
    role: str = "input"
    relpath: str | None = None
    required: bool = True

    @model_validator(mode="after")
    def _need_identity(self) -> InputRef:
        if not self.run_id and not self.artifact_id and not self.relpath:
            raise ValueError("input needs run_id, artifact_id or relpath")
        return self


class ScriptRef(Spec):
    path: str
    artifact_id: str | None = None


class RunSpec(Spec):
    """A run registration request. Immutable once finished."""

    method: str | None = None
    inputs: list[InputRef] = Field(
        default_factory=list,
        description="每个输入给出 artifact_id、run_id 或 relpath；只有一个指定产物时优先用 artifact_id",
    )
    script: ScriptRef | None = None
    parameters: dict[str, Any] = Field(default_factory=dict, description="分析参数，例如 resolution")
    environment: dict[str, Any] = Field(default_factory=dict)
    command: list[str] | None = None
    input_complete: bool = True
    note: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"\S")

    @field_validator("command")
    @classmethod
    def _command_is_argv(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("command must not be an empty list")
        if any(not part for part in value):
            raise ValueError("command parts must be non-empty strings")
        return value


class OutputSpec(Spec):
    relpath: str = Field(description="项目根目录内的产物相对路径")
    kind: ArtifactKind = ArtifactKind.OUTPUT
    protected: bool = False


class FinishSpec(Spec):
    execution_status: Literal["succeeded", "failed", "interrupted", "unknown"] = "succeeded"
    exit_code: int | None = None
    ended_at: str | None = None
    outputs: list[OutputSpec] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    environment: dict[str, Any] | None = None
    parameters: dict[str, Any] | None = None
    note: str | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"\S")


class ExternalJobObservationSpec(Spec):
    scheduler: str = Field(
        min_length=1, max_length=200, description="调度器或集群命名空间，例如 slurm:cluster-a"
    )
    job_id: str = Field(min_length=1, max_length=256, description="调度器分配的外部作业 ID")
    status: str = Field(min_length=1, max_length=100, description="从调度器观测到的原始作业状态")
    log_path: str | None = Field(default=None, min_length=1, description="项目内日志相对路径")
    observed_at: AwareDatetime | None = Field(
        default=None, description="带时区的观测时间；缺省时使用登记时间"
    )


class HandoffStart(RunSpec):
    idempotency_key: str = Field(max_length=200, pattern=r"\S")
    session_key: str = Field(pattern=r"\S")
    observation: ExternalJobObservationSpec
    next_steps: list[str] = Field(default_factory=list)

    @field_validator("session_key")
    @classmethod
    def _trim_session_key(cls, value: str) -> str:
        return value.strip()


class HandoffFinish(FinishSpec):
    idempotency_key: str = Field(max_length=200, pattern=r"\S")
    observation: ExternalJobObservationSpec


class ArtifactSpec(Spec):
    relpath: str
    kind: ArtifactKind = ArtifactKind.OUTPUT
    ownership: Ownership = Ownership.OWNED
    protected: bool = False
    producing_run_id: str | None = None
    note: str | None = None


CellLabel = Annotated[str, Field(min_length=1, max_length=160)]


class NumberLocator(Spec):
    key_column: CellLabel
    key: CellLabel
    group_column: CellLabel
    group: CellLabel
    column: CellLabel
    unit_column: CellLabel
    unit: CellLabel
    expected: CellLabel
    places: int = Field(ge=0, le=12, strict=True)
    rounding: Literal["half_even", "half_up"]


class EvidenceLocator(Spec):
    number: NumberLocator | None = None
    section: str = Field(min_length=1, max_length=160)
    panel: str | None = Field(default=None, min_length=1, max_length=80)


class EvidenceLink(Spec):
    run_id: str = Field(min_length=1, max_length=128)
    artifact_id: str = Field(min_length=1, max_length=128)
    relation: Literal["supports", "opposes", "limits", "unverified"]
    locator: EvidenceLocator
    excerpt: str | None = Field(default=None, max_length=400)
    scope: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(default_factory=list, max_length=100)


class ClaimSpec(Spec):
    text: str = Field(min_length=1, max_length=4000)
    links: list[EvidenceLink] = Field(min_length=1, max_length=100)
    supersedes_id: str | None = Field(default=None, min_length=1, max_length=128)
    scope: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(default_factory=list, max_length=100)


class DecisionSpec(Spec):
    task_id: str = Field(min_length=1, max_length=128)
    run_id: str = Field(min_length=1, max_length=128)
    alternatives: list[str] = Field(default_factory=list, max_length=100)
    reason: str = Field(min_length=1, max_length=2000)
    supersedes_id: str | None = None


class CheckpointSpec(Spec):
    task_id: str | None = Field(default=None, min_length=1, max_length=128)
    step_id: str | None = Field(default=None, min_length=1, max_length=128)
    task_action: Literal["save", "create", "rename", "complete", "reopen", "replace"] = "save"
    session_key: str = "default"
    task: str = Field(description="交接任务的简短名称或说明")
    module_id: str | None = None
    branch_id: str | None = None
    run_ids: list[str] = Field(default_factory=list, description="需要在新会话继续处理的运行 ID 列表")
    artifact_ids: list[str] = Field(default_factory=list)
    completed_steps: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    open_errors: list[str] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)


class InvalidateApprovalSpec(Spec):
    kind: Literal["invalidate"]
    run_id: str = Field(min_length=1)
    reason: str = Field(pattern=r"\S")


class AcceptApprovalSpec(Spec):
    kind: Literal["accept"]
    branch: str = Field(pattern=r"\S")


class PruneApprovalSpec(Spec):
    kind: Literal["prune"]
    branches: list[str] = Field(min_length=1)
    keep: list[str] = Field(default_factory=list)


ApprovalSpec = Annotated[
    InvalidateApprovalSpec | AcceptApprovalSpec | PruneApprovalSpec,
    Field(discriminator="kind"),
]


class ProgressUpdateSpec(Spec):
    module_id: str
    summary_line: str | None = None
    section_lines: list[str] = Field(default_factory=list)
    append: bool = False
    note: str | None = None


class ParameterEventSpec(Spec):
    module_id: str
    run_id: str | None = None
    key: str
    new_value: Any = None
    old_value: Any = None
    confirmed: bool = False
    evidence: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Records
# --------------------------------------------------------------------------- #
class Record(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Module(Record):
    id: str
    name: str
    relpath: str
    profile: str | None = None
    created_at: str


class Node(Record):
    id: str
    module_id: str
    logical_name: str
    method_type: str | None = None
    created_at: str


class Run(Record):
    id: str
    node_id: str
    version: int
    execution_status: str
    validation_status: str
    review_status: str
    validity: str
    invalidation_reason: str | None = None
    script_ref: str | None = None
    method: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    env: dict[str, Any] = Field(default_factory=dict)
    command: list[str] | None = None
    input_complete: bool = True
    started_at: str | None = None
    ended_at: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""

    @property
    def label(self) -> str:
        return f"{self.id[:8]} (v{self.version})"


class Artifact(Record):
    id: str
    producing_run_id: str | None = None
    relpath: str
    kind: str
    ownership: str
    protected: bool = False
    fingerprint: dict[str, Any] = Field(default_factory=dict)
    storage_status: str = "unknown"
    size_bytes: int | None = None
    created_at: str = ""


class Branch(Record):
    id: str
    module_id: str | None = None
    name: str
    status: str
    created_at: str
    accepted_at: str | None = None
    tips: list[str] = Field(default_factory=list)


class Event(Record):
    id: str
    revision: int
    actor: str
    interface: str
    action: str
    target_type: str | None = None
    target_id: str | None = None
    reason: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class OperationPlan(Record):
    id: str
    kind: str
    base_revision: int
    request: dict[str, Any] = Field(default_factory=dict)
    plan: dict[str, Any] = Field(default_factory=dict)
    digest: str
    status: str
    created_at: str
    expires_at: str


class Checkpoint(Record):
    id: str
    session_key: str
    module_id: str | None = None
    branch_id: str | None = None
    task: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    supersedes_id: str | None = None


class ValidationCheck(Record):
    check_id: str
    target: str
    status: Literal["pass", "fail", "warning", "manual", "not_applicable"]
    message: str
    evidence: dict[str, Any] = Field(default_factory=dict)
