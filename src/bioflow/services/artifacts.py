"""Artifact registration and listing.

Large files are never copied: only a path plus a fingerprint is stored. A
fingerprint is metadata by default; ``strong=True`` adds SHA-256 and is used
before destructive file operations.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..core.errors import BioFlowError, SafetyError, UsageError
from ..core.fingerprints import check_file, compare_fingerprints, file_fingerprint
from ..core.ids import now_iso
from ..core.models import ArtifactSpec, Ownership
from ..core.paths import normalize_relpath, relative_posix, resolve_project_path
from ..core.script_io import SUFFIXES
from ..runtime import Session
from ..storage.repositories import Repository

TEXT_SUFFIXES = {".txt", ".tsv", ".csv", ".json", ".md", ".svg"}
TEXT_LIMIT = 65536
PROTECTED_KINDS = {"input", "script", "evidence"}


FIGURE_LIMIT = 16 * 1024 * 1024
FIGURE_SUFFIXES = {".png", ".pdf", ".svg", ".tif", ".tiff", ".jpg", ".jpeg"}


def digest_limit(path, kind):
    if kind == "figure" and path.suffix.lower() in FIGURE_SUFFIXES:
        return FIGURE_LIMIT
    return TEXT_LIMIT


def digest_allowed(path, kind, size):
    if digest_limit(path, kind) == FIGURE_LIMIT:
        return isinstance(size, int) and 0 < size <= FIGURE_LIMIT
    return (
        isinstance(size, int)
        and 0 <= size <= TEXT_LIMIT
        and (
            path.suffix.lower() in TEXT_SUFFIXES
            or (kind == "script" and path.suffix.lower() in SUFFIXES)
        )
    )


def reuse_issue(artifact, observation):
    """A metadata match is useful for locating a file but cannot certify its bytes."""
    exists, reason = observation
    if reason or not exists:
        return reason or "file_unavailable"
    if not (artifact["fingerprint"] or {}).get("sha256"):
        return "digest_unverified"
    return None


def artifact_decision(artifact, observation, checks):
    """Combine the file proof with the producer's live dependency decision."""
    reason = reuse_issue(artifact, observation)
    reasons = [reason] if reason else []
    producer = artifact.get("producing_run_id")
    if not producer and artifact.get("kind") in {"output", "figure", "table"}:
        reasons.append("producer_unknown")
    if producer:
        decision = checks.get(producer)
        if decision is None:
            reasons.append("producer_unusable")
        elif not decision["reusable"]:
            reasons.extend(decision["reasons"]["reusable"])
    return {
        "integrity_verified": reason is None,
        "reusable": not reasons,
        **({"review_reasons": list(dict.fromkeys(reasons))} if reasons else {}),
    }


def artifact_availability(root: Path, artifact: dict[str, Any]) -> tuple[bool, str | None]:
    """Check stored proof for bounded files. Never substitute metadata for a skipped digest."""
    fp = artifact["fingerprint"] or {}
    try:
        path = resolve_project_path(root, artifact["relpath"])
        verify = (
            artifact["storage_status"] == "present"
            and not artifact.get("protected")
            and digest_allowed(path, artifact.get("kind"), fp.get("size"))
        )
        check = check_file(fp, path, verify_digest=verify)
    except BioFlowError:
        return False, "unsafe_path"
    except OSError:
        return False, "file_unavailable"
    if check.reason in ("missing", "not_regular"):
        return False, "missing_on_disk"
    if check.reason == "file_unavailable":
        return False, check.reason
    if artifact["storage_status"] != "present":
        return True, artifact["storage_status"]
    if not check.matches:
        return True, check.reason if check.strength == "none" else "fingerprint_changed"
    if fp.get("sha256") and check.strength != "sha256":
        return True, "digest_unverified"
    return True, None


def record_artifact(
    repo: Repository,
    *,
    root: Path,
    bundle,
    relpath: str,
    kind: str,
    ownership: str = Ownership.OWNED.value,
    protected: bool | None = None,
    producing_run_id: str | None = None,
    strong: bool = False,
    require_exists: bool = False,
) -> dict[str, Any]:
    norm = normalize_relpath(relpath)
    is_protected = bundle.is_protected(norm) if protected is None else protected
    if bundle.is_protected(norm):
        is_protected = True
        if kind not in PROTECTED_KINDS:
            raise SafetyError(
                "受保护目录下的文件只能登记为输入/脚本/证据，不能作为可管理成果",
                details={"relpath": norm, "kind": kind},
                recovery_hint="原始数据与参考资源由用户自行管理，BioFlow 不写入也不清理",
            )
        if ownership == Ownership.OWNED.value:
            ownership = Ownership.EXTERNAL.value

    path = resolve_project_path(root, norm)
    exists = path.exists()
    if require_exists and not exists:
        from ..core.errors import NotFoundError

        raise NotFoundError("登记的成果文件不存在", details={"relpath": norm})
    if exists and not path.is_file():
        raise UsageError("成果必须是普通文件", details={"relpath": norm})
    if path.is_symlink():
        raise SafetyError("不登记符号链接文件", details={"relpath": norm})

    fingerprint: dict[str, Any] = {}
    size: int | None = None
    if exists:
        # Shared scripts are read-only evidence, never archive candidates.
        if (
            not is_protected
            and (ownership == "owned" or kind == "script" and ownership == "shared")
            and digest_allowed(path, kind, path.stat().st_size)
        ):
            strong = True
        try:
            fingerprint = file_fingerprint(path, strong=strong, max_bytes=digest_limit(path, kind))
        except OSError as exc:
            raise SafetyError("登记期间文件不可读或身份变化，请重新核对") from exc
        size = fingerprint.get("size")
    status = "present" if exists else "missing"

    for existing in repo.artifacts(relpath=norm):
        if (
            existing["producing_run_id"] == producing_run_id
            and existing["kind"] == kind
            and existing["storage_status"] == "present"
            and exists
            and compare_fingerprints(existing["fingerprint"], fingerprint).matches
            and (
                existing["protected"]
                or not strong
                or existing["fingerprint"].get("sha256") == fingerprint.get("sha256")
            )
        ):
            if is_protected and not existing["protected"]:
                raise SafetyError("已登记为未保护，拒绝静默忽略保护升级")
            if existing["ownership"] != ownership:
                raise SafetyError("重复登记的归属不一致")
            return existing

    artifact_id = repo.insert_artifact(
        {
            "producing_run_id": producing_run_id,
            "relpath": norm,
            "kind": kind,
            "ownership": ownership,
            "protected": is_protected,
            "fingerprint": fingerprint,
            "storage_status": status,
            "size_bytes": size,
            "created_at": now_iso(),
        }
    )
    return repo.artifact(artifact_id)


def register_artifact(session: Session, spec: ArtifactSpec) -> dict[str, Any]:
    with session.write() as tx:
        repo = Repository(tx.conn)
        artifact = record_artifact(
            repo,
            root=session.root,
            bundle=session.bundle,
            relpath=spec.relpath,
            kind=spec.kind.value,
            ownership=spec.ownership.value,
            protected=spec.protected,
            producing_run_id=spec.producing_run_id,
            require_exists=False,
        )
        if spec.producing_run_id:
            repo.add_ref(spec.producing_run_id, artifact["id"], "output")
        session.event(
            tx,
            "artifact_registered",
            target_type="artifact",
            target_id=artifact["id"],
            payload={
                "relpath": artifact["relpath"],
                "kind": artifact["kind"],
                "storage_status": artifact["storage_status"],
            },
        )
        artifact = repo.artifact(artifact["id"])
        from . import index as index_service

        index_service.refresh_artifact(tx, artifact["id"])
    return artifact


def artifact_entries(
    session: Session,
    *,
    run_id: str | None = None,
    branch_id: str | None = None,
    valid_only: bool = False,
) -> list[dict[str, Any]]:
    repo = session.repo
    if run_id:
        run = repo.run(run_id)
        entries = repo.refs_of_run(run_id)
        if valid_only and (run["validity"] != "valid" or run["review_status"] == "rejected"):
            return []
    elif branch_id:
        from .branches import branch_closure

        closure = branch_closure(session, branch_id)
        entries = []
        for rid in closure:
            run = repo.find_run(rid)
            if run is None:
                continue
            if valid_only and run["validity"] != "valid":
                continue
            entries.extend(repo.refs_of_run(rid))
        run = None
    else:
        entries = repo.artifacts()
        run = None

    from .eligibility import assess_runs

    observed = {}
    producers = {a["producing_run_id"] for a in entries if a["producing_run_id"]}
    checks = assess_runs(session, producers, availability=observed)
    result = []
    for artifact in entries:
        path = session.root / artifact["relpath"]
        aid = artifact["id"]
        if aid not in observed:
            observed[aid] = artifact_availability(session.root, artifact)
        exists, reason = observed[aid]
        decision = artifact_decision(artifact, observed[aid], checks)
        if valid_only and not decision["reusable"]:
            continue
        drift = reason if artifact["storage_status"] == "present" else None
        producing = (
            repo.find_run(artifact["producing_run_id"]) if artifact["producing_run_id"] else None
        )
        if valid_only:
            if producing is None or producing["validity"] != "valid":
                continue
            if producing["review_status"] == "rejected":
                continue
        result.append(
            {
                **artifact,
                **decision,
                "exists": exists,
                "path": relative_posix(session.root, path) if exists else artifact["relpath"],
                "abs_path": str(path),
                "drift": drift,
                "producing_run": {
                    "id": producing["id"],
                    "version": producing["version"],
                    "validity": producing["validity"],
                }
                if producing
                else None,
            }
        )
    return result


def refresh_artifact_status(session: Session, artifact_id: str) -> dict[str, Any]:
    """Re-check a single artifact against the filesystem (used by doctor)."""
    artifact = session.repo.artifact(artifact_id)
    path = session.root / artifact["relpath"]
    if artifact["storage_status"] == "archived":
        return artifact
    if not path.exists():
        status = "missing"
    else:
        status = "present"
    if status != artifact["storage_status"]:
        with session.write() as tx:
            repo = Repository(tx.conn)
            repo.update_artifact(artifact_id, storage_status=status)
            session.event(
                tx,
                "artifact_status_refreshed",
                target_type="artifact",
                target_id=artifact_id,
                payload={"from": artifact["storage_status"], "to": status},
            )
        artifact = session.repo.artifact(artifact_id)
    return artifact


def file_size(path: Path) -> int:
    try:
        return os.stat(path).st_size
    except OSError:
        return 0
