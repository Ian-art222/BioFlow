"""Persist the latest reported observation of an externally managed job."""

from __future__ import annotations

from datetime import UTC
from typing import Any

from ..core.errors import ConflictError, UsageError
from ..core.ids import utcnow
from ..core.models import ExternalJobObservationSpec
from ..core.paths import normalize_relpath, resolve_project_path
from ..runtime import Session
from ..storage.database import WriteTx
from ..storage.repositories import Repository
from .nodes import resolve_run


def record_job_observation(
    session: Session, run_ref: str, spec: ExternalJobObservationSpec
) -> dict[str, Any]:
    with session.write() as tx:
        result = record_job_observation_in_tx(session, tx, run_ref, spec)
        tx.unchanged = result["observation_result"] != "recorded"
        return result


def record_job_observation_in_tx(
    session: Session, tx: WriteTx, run_ref: str, spec: ExternalJobObservationSpec
) -> dict[str, Any]:
    log_path = None
    if spec.log_path is not None:
        log_path = normalize_relpath(spec.log_path)
        resolve_project_path(session.root, log_path)

    recorded = utcnow()
    observed = (spec.observed_at or recorded).astimezone(UTC)
    observed_at = observed.isoformat(timespec="microseconds").replace("+00:00", "Z")
    run_id = resolve_run(session, run_ref)["id"]
    repo = Repository(tx.conn)
    previous = repo.external_job(run_id, spec.scheduler, spec.job_id)
    if previous is not None:
        if observed_at < previous["observed_at"]:
            return {"job": previous, "observation_result": "stale"}
        if log_path is None:
            log_path = previous["log_path"]
        if observed_at == previous["observed_at"]:
            if (spec.status, log_path) != (previous["status"], previous["log_path"]):
                raise ConflictError(
                    "同一观测时刻已登记不同的作业状态或日志路径",
                    details={"run_id": run_id, "job_id": spec.job_id, "observed_at": observed_at},
                    recovery_hint="请核对调度器记录，并提供实际的较新观测时间",
                )
            return {"job": previous, "observation_result": "unchanged"}

    job = {
        "run_id": run_id,
        "scheduler": spec.scheduler,
        "job_id": spec.job_id,
        "log_path": log_path,
        "status": spec.status,
        "observed_at": observed_at,
        "recorded_at": recorded.isoformat(timespec="microseconds").replace("+00:00", "Z"),
    }
    repo.upsert_external_job(job)
    session.event(
        tx, "external_job_observed", target_type="run", target_id=run_id, payload=job,
    )
    return {"job": job, "observation_result": "recorded"}


def list_external_jobs(
    session: Session, *, run_ref: str | None = None, scheduler: str | None = None,
    job_id: str | None = None, limit: int = 20,
) -> dict[str, Any]:
    if not 1 <= limit <= 100:
        raise UsageError("作业查询的 limit 必须介于 1 和 100")
    run_id = resolve_run(session, run_ref)["id"] if run_ref is not None else None
    jobs = session.repo.external_jobs(run_id=run_id, scheduler=scheduler, job_id=job_id, limit=limit + 1)
    return {"jobs": jobs[:limit], "truncated": len(jobs) > limit}
