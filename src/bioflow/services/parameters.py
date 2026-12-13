"""Actual parameters, observed changes and confirmation status.

Parameters recorded here are *observed* values. A parameter change is not a
scientific conclusion and defaults to ``confirmed=False`` until the user says
otherwise. Formal parameter documents are only touched by ``progress apply``
style explicit commands.
"""

from __future__ import annotations

from typing import Any

from ..core.ids import now_iso
from ..core.models import ParameterEventSpec
from ..runtime import Session


def list_parameters(
    session: Session,
    *,
    run_id: str | None = None,
    module_id: str | None = None,
) -> dict[str, Any]:
    repo = session.repo
    runs = [repo.run(run_id)] if run_id else repo.runs()
    node_names = {n["id"]: n["logical_name"] for n in repo.nodes()}
    if module_id:
        node_module = {n["id"]: n["module_id"] for n in repo.nodes()}
        runs = [r for r in runs if node_module.get(r["node_id"]) == module_id]
    entries = [
        {
            "run_id": run["id"],
            "node": node_names.get(run["node_id"]),
            "version": run["version"],
            "method": run["method"],
            "parameters": run["params"],
            "environment": run["env"],
            "validity": run["validity"],
            "ended_at": run["ended_at"],
            "source": "run_registration",
        }
        for run in runs
    ]
    events = repo.parameter_events(module_id=module_id, run_id=run_id)
    return {
        "runs": entries,
        "events": events,
        "warnings": [
            "未记录的环境或参数显示为“未记录”，不要推断为默认值"
        ]
        if any(not run["env"] for run in runs)
        else [],
    }


def record_parameter_event(session: Session, spec: ParameterEventSpec) -> dict[str, Any]:
    from ..storage.repositories import Repository

    repo = session.repo
    repo.module(spec.module_id)
    if spec.run_id:
        repo.run(spec.run_id)
    with session.write() as tx:
        repo = Repository(tx.conn)
        event_id = repo.insert_parameter_event(
            {
                "run_id": spec.run_id,
                "module_id": spec.module_id,
                "key": spec.key,
                "old_value": spec.old_value,
                "new_value": spec.new_value,
                "observed_at": now_iso(),
                "evidence": spec.evidence,
                "confirmed": spec.confirmed,
            }
        )
        session.event(
            tx,
            "parameter_event_recorded",
            target_type="module",
            target_id=spec.module_id,
            payload={
                "key": spec.key,
                "old": spec.old_value,
                "new": spec.new_value,
                "confirmed": spec.confirmed,
                "event_id": event_id,
            },
        )
    return {
        "event_id": event_id,
        "key": spec.key,
        "confirmed": spec.confirmed,
        "note": "未确认的参数变化不会被当作正式参数",
    }
