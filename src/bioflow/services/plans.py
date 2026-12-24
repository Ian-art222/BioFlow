"""Operation plans: reviewable, digest-bound, expiring authorisations.

Every high-risk operation follows the same three steps:

1. ``--dry-run``  pure read, writes nothing
2. ``--prepare``  persists a frozen plan (``.bioflow/plans/<id>.json``) with a digest
3. ``plan apply <id> --digest <hash>``  re-validates revision + fingerprints and applies

MCP can read and prepare plans, but a *change* tool needs a one-time token that
only the local CLI can mint (``bioflow plan approve <id>``). A boolean
``confirmed=true`` sent by a client is never treated as user authorisation.
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any

from ..core.errors import ConflictError, NotFoundError, SafetyError
from ..core.ids import canonical_json, json_digest, new_id, now_iso, parse_iso, utcnow
from ..runtime import Session
from ..storage.repositories import Repository

PLAN_TTL_HOURS = 24
TOKEN_TTL_MINUTES = 30
LOGIC_KINDS = {"invalidate", "prune", "progress", "parameters", "accept"}
FILE_KINDS = {"archive", "restore", "purge"}


def plan_digest(kind: str, base_revision: int, request: dict, plan: dict) -> str:
    return json_digest(
        {"kind": kind, "base_revision": base_revision, "request": request, "plan": plan}
    )


def prepare_plan(
    session: Session,
    *,
    kind: str,
    request: dict[str, Any],
    plan: dict[str, Any],
    ttl_hours: int = PLAN_TTL_HOURS,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    preview_revision = session.revision if expected_revision is None else expected_revision
    base_revision = preview_revision + 1  # the prepare transaction itself bumps once
    plan = dict(plan)
    plan["base_revision"] = base_revision
    digest = plan_digest(kind, base_revision, request, plan)
    plan_id = new_id()
    created = utcnow()
    expires = created + timedelta(hours=ttl_hours)
    with session.write() as tx:
        repo = Repository(tx.conn)
        if tx.revision != base_revision:
            raise ConflictError("项目状态在生成计划期间变化，请重新预览")
        repo.insert_plan(
            {
                "id": plan_id,
                "kind": kind,
                "base_revision": base_revision,
                "request": request,
                "plan": plan,
                "digest": digest,
                "status": "prepared",
                "created_at": created.isoformat(timespec="seconds").replace("+00:00", "Z"),
                "expires_at": expires.isoformat(timespec="seconds").replace("+00:00", "Z"),
            }
        )
        session.event(
            tx,
            "plan_prepared",
            target_type="plan",
            target_id=plan_id,
            payload={"kind": kind, "digest": digest, "base_revision": base_revision},
        )
    record = session.repo.plan(plan_id)
    _write_plan_file(session, record)
    return record


def _write_plan_file(session: Session, plan: dict[str, Any]) -> None:
    directory = session.root / ".bioflow" / "plans"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{plan['id']}.json"
    import json

    path.write_text(
        json.dumps(
            {
                "id": plan["id"],
                "kind": plan["kind"],
                "base_revision": plan["base_revision"],
                "digest": plan["digest"],
                "created_at": plan["created_at"],
                "expires_at": plan["expires_at"],
                "request": plan["request"],
                "plan": plan["plan"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def get_plan(session: Session, plan_id: str) -> dict[str, Any]:
    plan = session.repo.plan(plan_id)
    return plan


def list_plans(session: Session, *, status: str | None = None) -> list[dict[str, Any]]:
    return session.repo.plans(status=status)


def _check_plan_usable(session: Session, plan: dict[str, Any], digest: str | None) -> None:
    if plan["status"] != "prepared":
        raise ConflictError(
            f"计划状态为 {plan['status']}，不能再次应用",
            details={"plan_id": plan["id"], "status": plan["status"]},
        )
    if plan_digest(plan["kind"], plan["base_revision"], plan["request"], plan["plan"]) != plan["digest"]:
        raise SafetyError("计划内容与摘要不一致，拒绝应用")
    if digest is not None and digest != plan["digest"]:
        raise SafetyError(
            "计划 digest 不匹配，可能被修改过",
            details={"plan_id": plan["id"], "expected": plan["digest"], "given": digest},
            recovery_hint="请使用计划输出中的 digest，或重新 prepare",
        )
    try:
        expires = parse_iso(plan["expires_at"])
    except ValueError:
        expires = utcnow()
    if utcnow() > expires:
        with session.write() as tx:
            Repository(tx.conn).update_plan(plan["id"], status="expired")
            session.event(tx, "plan_expired", target_type="plan", target_id=plan["id"])
        raise ConflictError(
            "计划已过期，请重新预览并生成新计划",
            details={"plan_id": plan["id"], "expires_at": plan["expires_at"]},
        )
    session.db.require_revision(int(plan["base_revision"]))


def apply_plan(
    session: Session,
    plan_id: str,
    *,
    digest: str | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    plan = get_plan(session, plan_id)
    if token:
        token_row = _validate_token(session, token, expected_plan_id=plan_id)
        digest = digest or token_row["digest"]
    _check_plan_usable(session, plan, digest)

    kind = plan["kind"]
    if kind in {"workspace_upgrade", "workspace_rollback"}:
        from .upgrades import apply_upgrade

        if session.interface != "cli" or token is not None or not digest:
            raise SafetyError("工作区升级或回滚仅允许本地 CLI 使用计划摘要应用")
        return apply_upgrade(session, plan)
    if kind == "version_switch":
        from .versions import apply_switch

        if session.interface != "cli" or token is not None or not digest:
            raise SafetyError("成果切换仅允许本地 CLI 使用计划摘要应用")
        return apply_switch(session, plan)
    if kind in FILE_KINDS:
        from . import cleanup

        if token:
            _consume_token(session, token)
        if kind == "archive":
            return cleanup.apply_archive_plan(session, plan)
        if kind == "restore":
            return cleanup.apply_restore_plan(session, plan)
        return cleanup.apply_purge_plan(session, plan)

    with session.write() as tx:
        repo = Repository(tx.conn)
        # re-validate revision inside the write transaction
        current = repo.revision()
        if int(plan["base_revision"]) != current:
            raise ConflictError(
                "项目状态已变化，计划已过期",
                details={"expected": plan["base_revision"], "current": current},
            )
        if kind == "proposal_withdrawal":
            from .proposals import apply_withdrawal

            if session.interface != "cli" or token is not None or not digest:
                raise SafetyError("撤销提案仅允许本地 CLI 使用计划摘要应用")
            result = apply_withdrawal(session, repo, tx, plan)
        elif kind == "dependency_revision":
            from .dependency_versions import apply_revision

            if session.interface != "cli" or token is not None or not digest:
                raise SafetyError("修正依赖仅允许本地 CLI 使用计划摘要应用")
            result = apply_revision(session, repo, tx, plan)
        elif kind == "discovery":
            from .discovery import apply_discovery

            if session.interface != "cli" or token is not None or not digest:
                raise SafetyError("候选登记仅允许本地 CLI 使用计划摘要应用")
            result = apply_discovery(session, repo, tx, plan)
        elif kind == "recover":
            from .recovery import apply_frozen

            if session.interface != "cli" or token:
                raise SafetyError("一致性修补仅限本地 CLI 摘要确认")
            result = apply_frozen(session, tx, plan["plan"])
        elif kind == "invalidate":
            from .nodes import apply_invalidation

            result = apply_invalidation(session, repo, tx=tx, plan=plan)
        elif kind == "prune":
            from .branches import apply_prune

            result = apply_prune(session, repo, tx=tx, plan=plan)
        elif kind in {"progress", "parameters"}:
            from .progress import apply_document_plan

            result = apply_document_plan(session, repo, tx=tx, plan=plan)
            result = {k: v for k, v in result.items() if k != "content"}
        elif kind == "accept":
            from .branches import _apply_accept

            branch = repo.branch(plan["plan"]["branch_id"])
            _apply_accept(repo, session, tx, branch)
            result = {"branch": repo.branch(branch["id"]), "accepted": True}
        else:
            raise SafetyError("未知的计划类型", details={"kind": kind})
        repo.update_plan(plan_id, status="applied")
        if token:
            _consume_token_repo(repo, token)
        session.event(
            tx,
            f"plan_applied:{kind}",
            target_type="plan",
            target_id=plan_id,
            payload={"result": _short(result)},
        )
    result["plan"] = {**plan, "status": "applied"}
    return result


def _short(result: dict[str, Any]) -> dict[str, Any]:
    trimmed = {}
    for key, value in result.items():
        if isinstance(value, list) and len(value) > 20:
            trimmed[key] = value[:20] + ["..."]
        else:
            trimmed[key] = value
    return trimmed


# --------------------------------------------------------------------------- #
# One-time tokens (CLI minted, MCP consumed)
# --------------------------------------------------------------------------- #
def approval_blockers(plan: dict[str, Any], revision: int) -> list[dict[str, Any]]:
    blockers = []
    if plan["status"] != "prepared":
        blockers.append({
            "code": "not_prepared",
            "message": f"计划当前状态为 {plan['status']}",
        })
    try:
        expired = utcnow() >= parse_iso(plan["expires_at"])
    except ValueError:
        expired = True
    if expired:
        blockers.append({"code": "expired", "message": "计划已过期，请重新生成"})
    if plan["base_revision"] != revision:
        blockers.append({
            "code": "stale_revision",
            "message": "项目在生成计划后有变更，请重新预览并生成计划",
        })
    expected_digest = plan_digest(plan["kind"], plan["base_revision"], plan["request"], plan["plan"])
    if expected_digest != plan["digest"]:
        blockers.append({"code": "digest_mismatch", "message": "计划内容与摘要不一致"})
    return blockers


def approve_plan(session: Session, plan_id: str, *, ttl_minutes: int = TOKEN_TTL_MINUTES) -> dict:
    if session.interface != "cli":
        raise SafetyError("计划令牌只能从本地 CLI 签发")
    token = secrets.token_urlsafe(24)
    expires = utcnow() + timedelta(minutes=ttl_minutes)
    with session.write(bump_revision=False) as tx:
        repo = Repository(tx.conn)
        plan = repo.plan(plan_id)
        if plan["kind"] == "version_switch":
            raise SafetyError("成果版本切换仅限本地 CLI")
        if plan["kind"] == "proposal_withdrawal":
            raise SafetyError("撤销提案不签发令牌")
        if plan["kind"] == "dependency_revision":
            raise SafetyError("依赖修正不签发 MCP 令牌")
        if plan["kind"] == "discovery":
            raise SafetyError("候选登记不签发 MCP 令牌")
        if plan["kind"] in {"workspace_upgrade", "workspace_rollback"}:
            raise SafetyError("工作区升级或回滚不签发 MCP 令牌")
        if plan["kind"] == "proposal_review" and repo.has_live_token(plan_id, now_iso()):
            raise ConflictError("该提案已有有效授权")
        blockers = approval_blockers(plan, tx.revision)
        if blockers:
            raise ConflictError(
                "当前计划无法批准",
                details={"plan_id": plan_id, "status": plan["status"], "blockers": blockers},
            )
        repo.insert_token(
            {
                "token": token,
                "plan_id": plan_id,
                "scope": plan["kind"],
                "revision": tx.revision,
                "digest": plan["digest"],
                "created_at": now_iso(),
                "expires_at": expires.isoformat(timespec="seconds").replace("+00:00", "Z"),
            }
        )
        session.event(
            tx,
            "plan_approved",
            target_type="plan",
            target_id=plan_id,
            payload={"scope": plan["kind"], "expires_at": expires.isoformat()},
        )
    return {
        "plan_id": plan_id,
        "digest": plan["digest"],
        "token": token,
        "scope": plan["kind"],
        "expires_at": expires.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "note": "令牌只能使用一次；MCP 变更工具需要该令牌，不能由模型自行生成",
    }


def _validate_token(
    session: Session, token: str, *, expected_plan_id: str | None = None
) -> dict[str, Any]:
    row = session.repo.token(token)
    if row is None:
        raise SafetyError(
            "授权令牌无效",
            recovery_hint="请在本地 CLI 执行 bioflow plan approve <plan-id> 获取令牌",
        )
    if row["consumed_at"]:
        raise ConflictError("授权令牌已被使用", details={"plan_id": row["plan_id"]})
    try:
        expires = parse_iso(row["expires_at"])
    except ValueError:
        expires = utcnow()
    if utcnow() > expires:
        raise ConflictError("授权令牌已过期", details={"plan_id": row["plan_id"]})
    if expected_plan_id and row["plan_id"] != expected_plan_id:
        raise SafetyError(
            "授权令牌与计划不匹配",
            details={"token_plan": row["plan_id"], "requested_plan": expected_plan_id},
        )
    if session.revision != int(row["revision"]):
        raise ConflictError(
            "项目状态已变化，授权令牌失效",
            details={"token_revision": row["revision"], "current": session.revision},
        )
    return row


def _consume_token(session: Session, token: str) -> None:
    with session.write(bump_revision=False) as tx:
        repo = Repository(tx.conn)
        _consume_token_repo(repo, token)
        session.event(tx, "plan_token_consumed", payload={"token_suffix": token[-6:]})


def _consume_token_repo(repo: Repository, token: str) -> None:
    repo.consume_token(token)


def resolve_token(session: Session, token: str) -> dict[str, Any]:
    row = _validate_token(session, token)
    return get_plan(session, row["plan_id"])


def plan_file_path(session: Session, plan_id: str) -> Path:
    return session.root / ".bioflow" / "plans" / f"{plan_id}.json"


def read_plan_file(path: Path) -> dict[str, Any]:
    import json

    if not path.exists():
        raise NotFoundError("计划文件不存在", details={"path": str(path)})
    data = json.loads(path.read_text(encoding="utf-8"))
    expected = plan_digest(
        data["kind"], data["base_revision"], data.get("request", {}), data.get("plan", {})
    )
    if expected != data.get("digest"):
        raise SafetyError("计划文件内容与 digest 不符", details={"path": str(path)})
    return data


def canonical_body(kind: str, base_revision: int, request: dict, plan: dict) -> str:
    return canonical_json(
        {"kind": kind, "base_revision": base_revision, "request": request, "plan": plan}
    )
