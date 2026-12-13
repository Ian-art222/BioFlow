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
from ..core.fingerprints import file_fingerprint, fingerprint_matches
from ..core.ids import now_iso
from ..core.models import ArtifactSpec, Ownership
from ..core.paths import normalize_relpath, relative_posix, resolve_project_path
from ..runtime import Session
from ..storage.repositories import Repository

PROTECTED_KINDS = {"input", "script", "evidence"}


def artifact_availability(root: Path, artifact: dict[str, Any]) -> tuple[bool, str | None]:
    """Check whether an artifact path can be used, without reading file contents."""
    try:
        path = resolve_project_path(root, artifact["relpath"])
        if not path.is_file():
            return False, "missing_on_disk"
        observed = file_fingerprint(path)
    except BioFlowError:
        return False, "unsafe_path"
    except OSError:
        return False, "file_unavailable"
    if artifact["storage_status"] != "present":
        return True, artifact["storage_status"]
    registered = artifact["fingerprint"]
    if any(
        key in registered and registered[key] != observed[key]
        for key in ("size", "mtime_ns", "inode", "device")
    ):
        return True, "fingerprint_changed"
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
        fingerprint = file_fingerprint(path, strong=strong)
        size = fingerprint.get("size")
    status = "present" if exists else "missing"

    for existing in repo.artifacts(relpath=norm):
        if (
            existing["producing_run_id"] == producing_run_id
            and existing["kind"] == kind
            and existing["storage_status"] == "present"
            and existing["fingerprint"].get("size") == fingerprint.get("size")
            and existing["fingerprint"].get("mtime_ns") == fingerprint.get("mtime_ns")
        ):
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

    result = []
    for artifact in entries:
        path = session.root / artifact["relpath"]
        exists = path.exists()
        drift = None
        if artifact["storage_status"] == "present" and not exists:
            drift = "missing_on_disk"
        elif (
            artifact["storage_status"] == "present"
            and exists
            and artifact["fingerprint"]
            and not fingerprint_matches(artifact["fingerprint"], path)
        ):
            drift = "fingerprint_changed"
        producing = repo.find_run(artifact["producing_run_id"]) if artifact["producing_run_id"] else None
        if valid_only:
            if producing is None or producing["validity"] != "valid":
                continue
            if producing["review_status"] == "rejected":
                continue
        result.append(
            {
                **artifact,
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
