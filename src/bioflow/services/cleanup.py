"""Safe archiving and permanent reclamation (tombstoned, CLI-only).

Archiving is *not* a database transaction and a filesystem rename at once, so it
is implemented as a recoverable state machine with a per-file operation log
(TDD 8.3). Every move is preceded by a fresh fingerprint check, and files that
are shared, protected, of unknown ownership or outside the project are never
touched.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from ..core.errors import (
    ConflictError,
    NotFoundError,
    SafetyError,
    UsageError,
)
from ..core.fingerprints import file_fingerprint, fingerprint_matches
from ..core.ids import json_digest, new_id, now_iso
from ..core.paths import move_no_replace, resolve_project_path
from ..core.policy import load_policy
from ..runtime import Session
from ..storage.repositories import Repository
from .artifacts import digest_allowed, digest_limit

TRASH_DIR = ".bioflow/trash"


def _is_hardlink(path: Path) -> bool:
    try:
        return path.stat().st_nlink > 1
    except OSError:
        return False


def _formal_documents(session: Session) -> set[str]:
    policy = session.policy
    return {policy.documents.progress, policy.documents.parameters}


def _artifact_blockers(
    session: Session,
    artifact: dict[str, Any],
    *,
    target_runs: set[str],
    keep_runs: set[str],
) -> list[str]:
    repo = session.repo
    reasons: list[str] = []
    relpath = artifact["relpath"]
    if artifact["protected"]:
        reasons.append("artifact 标记为受保护")
    if artifact["ownership"] != "owned":
        reasons.append(f"归属不是 owned（{artifact['ownership']}）")
    module = repo.module_by_relpath(relpath.split("/")[0])
    if session.bundle.is_protected(relpath) or session.is_protected(relpath, module):
        reasons.append("位于受保护目录")
    if relpath in _formal_documents(session) or relpath in {"bioflow.yaml"}:
        reasons.append("正式文档/配置文件不可归档")
    if relpath.startswith(".bioflow/"):
        reasons.append("管理元数据不可归档")
    if artifact["kind"] in {"script"}:
        reasons.append("共享脚本不作为归档候选")
    if artifact["storage_status"] != "present":
        reasons.append(f"存储状态为 {artifact['storage_status']}")
    for ref in repo.refs_for_artifact(artifact["id"]):
        if ref["run_id"] in keep_runs:
            reasons.append(f"保留运行 {ref['run_id'][:8]} 引用该文件")
        elif ref["run_id"] not in target_runs:
            reasons.append(f"运行 {ref['run_id'][:8]} 引用该文件且不在剪枝范围")
        else:
            run = repo.find_run(ref["run_id"])
            if run and run["execution_status"] in {"registered", "running"}:
                reasons.append(f"运行 {ref['run_id'][:8]} 尚未结束")
    siblings = [a for a in repo.artifacts(relpath=relpath) if a["storage_status"] == "present"]
    if any(a["protected"] or a["ownership"] != "owned" for a in repo.artifacts(relpath=relpath)):
        reasons.append("同一路径关联受保护或非独占版本")
    if len(siblings) > 1:
        reasons.append("同一路径存在多个 present 版本，需要人工确认")
    try:
        path = resolve_project_path(session.root, relpath, must_exist=True)
    except (NotFoundError, SafetyError) as exc:
        reasons.append(f"路径不可用: {exc}")
        return reasons
    if path.is_symlink():
        reasons.append("符号链接不安全")
    if not path.is_file():
        reasons.append("不是普通文件")
    if _is_hardlink(path):
        reasons.append("硬链接文件（可能被外部共享）")
    if reasons:
        return reasons
    if (not digest_allowed(path, artifact["kind"], artifact["fingerprint"].get("size"))
            or not fingerprint_matches(artifact["fingerprint"], path, strong=True)):
        reasons.append("缺乏原始强指纹或与登记不符")
    return reasons


def collect_archive_candidates(
    session: Session,
    *,
    run_ids: list[str] | None = None,
    branch_names: list[str] | None = None,
    artifact_ids: set[str] | None = None,
    switching_from: str | None = None,
) -> dict[str, Any]:
    from .branches import partition_branches, resolve_branch
    from .versions import current_files

    repo = session.repo
    protected_versions = current_files(repo, switching_from)

    if branch_names and run_ids:
        raise UsageError("--run 与 --branch 不可混用")
    selected = [resolve_branch(session, name) for name in branch_names or []]
    if any(b["status"] == "accepted" for b in selected):
        raise SafetyError("不可归档已接受分支")
    _, _, target_runs, retained = partition_branches(repo, {b["id"] for b in selected})
    if selected:
        target_runs -= retained
    elif run_ids:
        target_runs = set(run_ids)
        for run_id in run_ids:
            repo.run(run_id)
    else:
        raise UsageError(
            "归档需要明确范围：--run <run-id> 或 --branch <name>",
            recovery_hint="BioFlow 不会对全项目做猜测式清理",
        )
    keep_runs = retained | {r["id"] for r in repo.runs() if r["id"] not in target_runs}

    candidates: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    seen: set[str] = set()
    for run_id in sorted(target_runs):
        for artifact in repo.refs_of_run(run_id):
            if artifact_ids is not None and artifact["id"] not in artifact_ids:
                continue
            if artifact["id"] in seen:
                continue
            seen.add(artifact["id"])
            reasons = _artifact_blockers(
                session, artifact, target_runs=target_runs, keep_runs=keep_runs
            )
            if artifact["id"] in protected_versions:
                reasons.append("当前成果版本，请先执行 version switch")
            entry = {
                "artifact_id": artifact["id"],
                "relpath": artifact["relpath"],
                "kind": artifact["kind"],
                "size_bytes": artifact.get("size_bytes"),
                "producing_run_id": artifact.get("producing_run_id"),
                "fingerprint": artifact["fingerprint"],
            }
            if reasons:
                blocked.append({**entry, "reasons": reasons})
            else:
                candidates.append(entry)

    estimated = sum(int(c.get("size_bytes") or 0) for c in candidates)
    warnings: list[str] = []
    if blocked:
        warnings.append(f"{len(blocked)} 个文件因安全原因被排除，不会自动清理")
    return {
        "target_runs": sorted(target_runs),
        "candidates": candidates,
        "blocked": blocked,
        "estimated_bytes": estimated,
        "warnings": warnings,
        "base_revision": session.revision,
    }


def prepare_archive(
    session: Session,
    *,
    run_ids: list[str] | None = None,
    branch_names: list[str] | None = None,
    artifact_ids: set[str] | None = None,
) -> dict[str, Any]:
    from .plans import prepare_plan

    if not session.policy.cleanup.archive_enabled:
        raise SafetyError(
            "配置中已关闭归档功能",
            details={"cleanup.archive_enabled": False},
        )
    revision = session.revision
    run_ids = list(dict.fromkeys(run_ids or []))
    preview = collect_archive_candidates(
        session, run_ids=run_ids, branch_names=branch_names, artifact_ids=artifact_ids
    )
    if artifact_ids is not None and not preview["candidates"]:
        raise SafetyError("没有可回收的版本文件", details={"blocked": preview["blocked"]})
    plan_id = new_id()
    items = []
    for candidate in preview["candidates"]:
        filename = Path(candidate["relpath"]).name
        items.append(
            {
                **candidate,
                "archive_relpath": f"{TRASH_DIR}/{plan_id}/{candidate['artifact_id']}/{filename}",
            }
        )
    body = {**preview, "items": items, "plan_id": plan_id,
            "policy_digest": json_digest(session.bundle.raw)}
    plan = prepare_plan(
        session,
        kind="archive",
        request={"run_ids": run_ids or [], "branches": branch_names or []},
        plan=body,
        expected_revision=revision,
    )
    return {"plan": plan, "preview": preview, "items": items}


def preview_restore(session: Session, artifact_ids: list[str]) -> dict[str, Any]:
    revision = session.revision

    repo = session.repo
    items = []
    for artifact_id in dict.fromkeys(artifact_ids):
        artifact = repo.artifact(artifact_id)
        if artifact["storage_status"] != "archived":
            raise ConflictError(
                "只有已归档的成果可以恢复",
                details={"artifact_id": artifact_id, "status": artifact["storage_status"]},
            )
        if not artifact["fingerprint"].get("sha256"):
            raise ConflictError("旧记录缺少登记时摘要，待人工核验")
        target = resolve_project_path(session.root, artifact["relpath"])
        op = next(
            (
                o
                for o in _all_file_operations(repo)
                if o["artifact_id"] == artifact_id and o["phase"] in {"moved", "restored"}
            ),
            None,
        )
        if op is None:
            raise ConflictError(
                "找不到归档操作记录，无法安全恢复",
                details={"artifact_id": artifact_id},
            )
        items.append(
            {
                "artifact_id": artifact_id,
                "relpath": artifact["relpath"],
                "archive_relpath": op["archive_relpath"],
                "target_exists": target.exists(),
                "fingerprint": artifact["fingerprint"],
            }
        )
    conflicts = [
        {"artifact_id": i["artifact_id"], "reason": "原路径已存在文件"}
        for i in items
        if i["target_exists"]
    ]
    return {"plan": None, "items": items, "conflicts": conflicts, "base_revision": revision}


def prepare_restore(session: Session, artifact_ids: list[str]) -> dict[str, Any]:
    from .plans import prepare_plan

    preview = preview_restore(session, artifact_ids)
    preview["policy_digest"] = json_digest(session.bundle.raw)
    preview["plan"] = prepare_plan(
        session,
        kind="restore",
        request={"artifact_ids": artifact_ids},
        plan={key: value for key, value in preview.items() if key != "plan"},
        expected_revision=preview["base_revision"],
    )
    return preview


def _all_file_operations(repo: Repository) -> list[dict[str, Any]]:
    rows = repo.conn.execute(
        "SELECT * FROM file_operations ORDER BY rowid DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def _claim_plan(repo: Repository, plan: dict[str, Any]) -> None:
    from .plans import approval_blockers

    if repo.plan(plan["id"]) != plan or approval_blockers(plan, repo.revision()):
        raise ConflictError("文件操作计划已变化或过期，请重新预览")
    repo.update_plan(plan["id"], status="applying")


def _check_move(session: Session, relpath: str, source: Path) -> None:
    if session.is_protected(relpath) or relpath in _formal_documents(session) or relpath == "bioflow.yaml":
        raise SafetyError("当前策略禁止移动此文件")
    if not source.is_file() or _is_hardlink(source):
        raise SafetyError("移动只允许独立普通文件")


def apply_archive_plan(session: Session, plan: dict[str, Any]) -> dict[str, Any]:
    return _transfer(session, plan, restore=False)


def apply_restore_plan(session: Session, plan: dict[str, Any]) -> dict[str, Any]:
    if plan["plan"].get("conflicts"):
        raise ConflictError("恢复目标已存在文件，拒绝覆盖")
    return _transfer(session, plan, restore=True)


def _checked_move(session, repo, plan, item, restore):
    aid = item["artifact_id"]
    artifact = repo.artifact(aid)
    rel = item["relpath"]
    fp = item["fingerprint"]
    if (artifact["relpath"] != rel or artifact["fingerprint"] != fp
            or artifact["protected"] or artifact["ownership"] != "owned"):
        raise ConflictError("成果身份或保护状态变化")
    original = resolve_project_path(session.root, rel)
    if not digest_allowed(original, artifact["kind"], fp.get("size")):
        raise ConflictError("无法在受控范围内核验原始强指纹")
    archived = resolve_project_path(session.root, item["archive_relpath"], allow_metadata=True)
    archived.relative_to(session.root / TRASH_DIR)
    if restore:
        op = _archive_operation(repo, aid)
        if (not op or op["archive_relpath"] != item["archive_relpath"]
                or not any(row["id"] == op["id"] and row["expected_fingerprint"] == fp
                           for row in repo.file_operations(op["plan_id"]))
                or artifact["storage_status"] != "archived"
                or any(a["storage_status"] == "present" or a["protected"] or a["ownership"] != "owned"
                       for a in repo.artifacts(relpath=rel))):
            raise ConflictError("归档来源或路径占用发生变化")
        src, dst = archived, original
    else:
        req = plan["request"]
        if not session.policy.cleanup.archive_enabled:
            raise SafetyError("当前策略已禁用归档")
        fresh = collect_archive_candidates(
            session, run_ids=req["run_ids"], branch_names=req["branches"], artifact_ids={aid},
            switching_from=plan["plan"]["previous"] if plan["kind"] == "version_switch" else None,
        )
        if aid not in {a["artifact_id"] for a in fresh["candidates"]}:
            raise ConflictError("文件或保留范围已变更")
        src, dst = original, archived
    _check_move(session, rel, src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink() or src.stat().st_dev != dst.parent.stat().st_dev:
        raise ConflictError("目标被占用或跨设备")
    current = load_policy(session.root)
    module = repo.module_by_relpath(rel.split("/")[0])
    if (json_digest(current.raw) != plan["plan"].get("policy_digest")
            or current.is_protected(rel, module)
            or (not restore and not current.applicable_to(module).cleanup.archive_enabled)):
        raise SafetyError("磁盘策略已改变或不允许移动，请重新预览")
    if not fingerprint_matches(fp, src, strong=True):
        raise ConflictError("原始强指纹不符，拒绝移动")
    move_no_replace(src, dst)
    if not fingerprint_matches(fp, dst, strong=True):
        raise ConflictError("移动后身份不符，请人工核对")


def _transfer(session, plan, *, restore):
    items = plan["plan"]["items"]
    pid, kind = plan["id"], plan["kind"]
    switching = kind == "version_switch"
    restore_ids = set(plan["plan"].get("restore_ids", ())) if switching else set()
    key = "transferred" if switching else ("restored" if restore else "moved")
    with session.write() as tx:
        repo = Repository(tx.conn)
        _claim_plan(repo, plan)
        operations = {}
        for item in items:
            aid = item["artifact_id"]
            if aid in operations:
                raise ConflictError("计划含重复成果")
            operations[aid] = repo.insert_file_operation({
                "plan_id": pid, "artifact_id": aid,
                "old_relpath": item["relpath"], "archive_relpath": item["archive_relpath"],
                "expected_fingerprint": item["fingerprint"], "phase": "pending",
            })
        session.event(tx, kind + "_started", target_type="plan", target_id=pid,
                      payload={"files": len(items)})
        expected = tx.revision
    completed, failed = [], []
    for item in items:
        aid = item["artifact_id"]
        try:
            with session.write() as tx:
                repo = Repository(tx.conn)
                if repo.revision() != expected or repo.plan(pid)["status"] != "applying":
                    raise ConflictError("项目修订已变化，操作停止")
                restoring = restore or aid in restore_ids
                if switching and not restoring:
                    from .versions import check_target

                    check_target(session, plan)
                _checked_move(session, repo, plan, item, restoring)
                repo.update_file_operation(operations[aid], phase="restored" if restoring else "moved")
                repo.update_artifact(aid, storage_status="present" if restoring else "archived")
                session.event(tx, "artifact_restored" if restoring else "artifact_archived",
                              target_type="artifact", target_id=aid,
                              payload={"operation_id": operations[aid], "relpath": item["relpath"],
                                       "archive_relpath": item["archive_relpath"]})
                expected = tx.revision
            completed.append({k: item[k] for k in ("artifact_id", "relpath", "archive_relpath")})
        except Exception as exc:
            with session.write() as tx:
                repo = Repository(tx.conn)
                if repo.plan(pid)["status"] != "applying":
                    raise ConflictError("操作已经由其他会话处理") from exc
                repo.update_file_operation(operations[aid], phase="failed", error=str(exc))
                session.event(tx, kind + "_failed", target_type="artifact", target_id=aid,
                              payload={"operation_id": operations[aid]})
            failed.append({"artifact_id": aid, "relpath": item["relpath"], "error": str(exc)})
            break
    status = "applied" if not failed else ("partial" if completed else "failed")
    with session.write() as tx:
        repo = Repository(tx.conn)
        if repo.plan(pid)["status"] != "applying":
            raise ConflictError("操作已由其他会话处理")
        if switching and status == "applied":
            from .versions import select

            if repo.revision() != expected:
                raise ConflictError("项目修订变化，请重新核对版本")
            select(session, tx, plan)
        repo.update_plan(pid, status=status)
        session.event(tx, kind + "_finished", target_type="plan", target_id=pid,
                      payload={key: len(completed), "failed": len(failed), "status": status})
    return {"plan_id": pid, "status": status, key: completed, "failed": failed,
            "pending": len(items) - len(completed) - len(failed),
            "note": "中断后先执行 recover 检查，科学状态不变。"}


def _archive_operation(repo: Repository, artifact_id: str) -> dict[str, Any] | None:
    """Latest move that put this artifact into ``.bioflow/trash``."""
    for op in _all_file_operations(repo):
        if op["artifact_id"] == artifact_id and op["phase"] == "moved":
            return op
    return None


def _purge_blockers(
    session: Session, artifact: dict[str, Any], op: dict[str, Any] | None
) -> list[str]:
    """Every reason that forbids *physically* deleting this archived file.

    Permanent deletion is the only destructive operation BioFlow performs. It is
    allowed only for an artifact that was archived by BioFlow itself, whose
    archive copy still matches its recorded fingerprint, and that is referenced
    exclusively by runs the user already rejected or that were invalidated.
    Unknown or still-current references always block.
    """
    repo = session.repo
    reasons: list[str] = []
    if not session.policy.cleanup.permanent_delete_enabled:
        reasons.append(
            "项目配置 cleanup.permanent_delete_enabled=false，未开启永久回收"
        )
    if artifact["storage_status"] != "archived":
        reasons.append(f"成果存储状态为 {artifact['storage_status']}，只有 archived 可回收")
    if artifact["protected"]:
        reasons.append("成果标记为受保护")
    if artifact["ownership"] != "owned":
        reasons.append(f"归属不是 owned（{artifact['ownership']}）")
    if not artifact["fingerprint"]:
        reasons.append("成果没有登记指纹，无法在删除前复核内容")
    if op is None:
        reasons.append("找不到由 BioFlow 记录的归档移动，拒绝回收")
        return reasons
    archive_relpath = op["archive_relpath"]
    trash_root = (session.root / TRASH_DIR).resolve()
    archive_path = (session.root / archive_relpath).resolve()
    try:
        archive_path.relative_to(trash_root)
    except ValueError:
        reasons.append("归档路径不在 .bioflow/trash 内")
        return reasons
    if archive_path.is_symlink():
        reasons.append("归档路径是符号链接")
    if not archive_path.exists():
        reasons.append("归档文件不存在（可能已被移动或删除）")
        return reasons
    if not archive_path.is_file():
        reasons.append("归档路径不是普通文件")
    if _is_hardlink(archive_path):
        reasons.append("归档文件仍有硬链接，可能被外部引用")
    if (not reasons and (not digest_allowed(archive_path, artifact["kind"], artifact["fingerprint"].get("size"))
                         or not fingerprint_matches(artifact["fingerprint"], archive_path, strong=True))):
        reasons.append("归档缺乏原始强指纹或与登记不符，拒绝永久删除")
    for ref in repo.refs_for_artifact(artifact["id"]):
        run = repo.find_run(ref["run_id"])
        if run is None:
            reasons.append(f"引用运行 {ref['run_id'][:8]} 不存在，引用状态未知")
        elif run["validity"] != "invalidated" and run["review_status"] != "rejected":
            reasons.append(
                f"运行 {run['id'][:8]} 仍为 validity={run['validity']}、"
                f"review_status={run['review_status']}，拒绝回收"
            )
        elif run["execution_status"] in {"registered", "running"}:
            reasons.append(f"运行 {run['id'][:8]} 尚未结束")
    return reasons


def collect_purge_candidates(
    session: Session, artifact_ids: list[str]
) -> dict[str, Any]:
    if not artifact_ids:
        raise UsageError(
            "永久回收必须显式指定 --purge <artifact-id>",
            recovery_hint="先用 bioflow gc 查看已归档对象",
        )
    repo = session.repo
    items: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    seen: set[str] = set()
    for artifact_id in artifact_ids:
        if artifact_id in seen:
            continue
        seen.add(artifact_id)
        artifact = repo.artifact(artifact_id)
        op = _archive_operation(repo, artifact_id)
        reasons = _purge_blockers(session, artifact, op)
        entry = {
            "artifact_id": artifact_id,
            "relpath": artifact["relpath"],
            "kind": artifact["kind"],
            "size_bytes": artifact.get("size_bytes"),
            "fingerprint": artifact["fingerprint"],
            "archive_relpath": op["archive_relpath"] if op else None,
        }
        if reasons:
            blocked.append({**entry, "reasons": reasons})
        else:
            items.append(entry)
    return {
        "items": items,
        "blocked": blocked,
        "estimated_bytes": sum(int(i.get("size_bytes") or 0) for i in items),
        "permanent_delete_enabled": session.policy.cleanup.permanent_delete_enabled,
        "base_revision": session.revision,
        "warnings": [
            "永久回收不可恢复；成果元数据与墓碑会保留在数据库中"
        ]
        if items
        else [],
    }


def prepare_purge(session: Session, artifact_ids: list[str]) -> dict[str, Any]:
    from .plans import prepare_plan

    if not session.policy.cleanup.permanent_delete_enabled:
        raise SafetyError(
            "永久回收未开启",
            details={"cleanup.permanent_delete_enabled": False},
            recovery_hint=(
                "确认已理解不可恢复风险后，在 bioflow.yaml 设置 "
                "cleanup.permanent_delete_enabled: true，再重新预览"
            ),
        )
    preview = collect_purge_candidates(session, artifact_ids)
    if preview["blocked"]:
        raise SafetyError(
            "有成果不满足永久回收条件，已全部拒绝",
            details={"blocked": preview["blocked"]},
            recovery_hint="逐一处理 blocked 原因后再生成计划；BioFlow 不会部分删除",
        )
    plan = prepare_plan(
        session,
        kind="purge",
        request={"artifact_ids": artifact_ids},
        plan={**preview, "base_revision": session.revision},
    )
    return {"plan": plan, "preview": preview, "items": preview["items"]}


def apply_purge_plan(session: Session, plan: dict[str, Any]) -> dict[str, Any]:
    """Unlink archived files that are re-verified at apply time.

    The artifact row is *not* deleted: ``storage_status`` becomes ``purged`` and
    a tombstone event records path, fingerprint and size, so provenance and the
    audit trail survive the bytes.
    """
    items = plan["plan"].get("items", [])
    plan_id = plan["id"]
    with session.write() as tx:
        _claim_plan(Repository(tx.conn), plan)
        session.event(
            tx,
            "purge_started",
            target_type="plan",
            target_id=plan_id,
            payload={"files": len(items)},
        )

    purged: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for item in items:
        artifact = session.repo.artifact(item["artifact_id"])
        op = _archive_operation(session.repo, item["artifact_id"])
        reasons = _purge_blockers(session, artifact, op)
        if reasons:
            failed.append(
                {"artifact_id": item["artifact_id"], "relpath": item["relpath"],
                 "error": "; ".join(reasons)}
            )
            continue
        try:
            path = resolve_project_path(
                session.root, item["archive_relpath"], allow_metadata=True
            ).resolve()
            path.relative_to((session.root / TRASH_DIR).resolve())
        except (SafetyError, ValueError) as exc:
            failed.append(
                {"artifact_id": item["artifact_id"], "relpath": item["relpath"],
                 "error": f"归档路径不安全: {exc}"}
            )
            continue
        fingerprint = file_fingerprint(path, strong=True, max_bytes=digest_limit(path, artifact["kind"]))
        if not fingerprint.get("sha256") or fingerprint != artifact["fingerprint"]:
            failed.append({"artifact_id": item["artifact_id"], "relpath": item["relpath"],
                           "error": "归档身份变化，拒绝永久删除"})
            continue
        try:
            path.unlink()
        except OSError as exc:
            failed.append(
                {"artifact_id": item["artifact_id"], "relpath": item["relpath"],
                 "error": f"删除失败: {exc}"}
            )
            continue
        with session.write() as tx:
            repo = Repository(tx.conn)
            repo.update_artifact(item["artifact_id"], storage_status="purged")
            session.event(
                tx,
                "artifact_purged",
                target_type="artifact",
                target_id=item["artifact_id"],
                reason="用户通过 CLI 计划确认永久回收",
                payload={
                    "tombstone": {
                        "artifact_id": item["artifact_id"],
                        "relpath": item["relpath"],
                        "archive_relpath": item["archive_relpath"],
                        "kind": item["kind"],
                        "size_bytes": item.get("size_bytes"),
                        "fingerprint": fingerprint,
                    }
                },
            )
        purged.append(
            {"artifact_id": item["artifact_id"], "relpath": item["relpath"],
             "tombstone": True}
        )

    status = "applied" if not failed else ("partial" if purged else "failed")
    with session.write() as tx:
        repo = Repository(tx.conn)
        repo.update_plan(plan_id, status=status)
        session.event(
            tx,
            "purge_finished",
            target_type="plan",
            target_id=plan_id,
            payload={"purged": len(purged), "failed": len(failed), "status": status},
        )
    return {
        "plan_id": plan_id,
        "status": status,
        "purged": purged,
        "failed": failed,
        "note": "文件已永久删除；artifact 行与墓碑事件保留，不可恢复",
    }


def purge_archived(session: Session, plan_id: str) -> dict[str, Any]:
    """Compatibility shim: a purge must go through a frozen plan."""
    plan = session.repo.plan(plan_id)
    if plan["kind"] != "purge":
        raise SafetyError("该计划不是永久回收计划", details={"kind": plan["kind"]})
    return apply_purge_plan(session, plan)


def gc_candidates(session: Session) -> dict[str, Any]:
    repo = session.repo
    archived = repo.artifacts(storage_status="archived")
    total = sum(int(a.get("size_bytes") or 0) for a in archived)
    return {
        "archived_artifacts": [
            {
                "id": a["id"],
                "relpath": a["relpath"],
                "size_bytes": a.get("size_bytes"),
                "kind": a["kind"],
                "purge_eligible": not _purge_blockers(
                    session, a, _archive_operation(repo, a["id"])
                ),
            }
            for a in archived
        ],
        "total_bytes": total,
        "permanent_delete_enabled": session.policy.cleanup.permanent_delete_enabled,
        "blocked": False,
        "note": (
            "永久回收需显式 `bioflow gc --purge <artifact-id> --prepare`，"
            "并由 `plan apply` 确认；Garbage collection 永不提供 MCP 入口"
        ),
    }


def trash_usage(session: Session) -> dict[str, Any]:
    root = session.root / TRASH_DIR
    if not root.exists():
        return {"path": str(root), "files": 0, "bytes": 0}
    files = 0
    total = 0
    for path in root.rglob("*"):
        if path.is_file() and path.name != ".gitignore":
            files += 1
            total += path.stat().st_size
    return {"path": str(root), "files": files, "bytes": total}


def disk_free_bytes(path: Path) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


__all__ = [
    "collect_archive_candidates",
    "prepare_archive",
    "prepare_restore",
    "apply_archive_plan",
    "apply_restore_plan",
    "collect_purge_candidates",
    "prepare_purge",
    "apply_purge_plan",
    "gc_candidates",
    "purge_archived",
    "trash_usage",
    "now_iso",
]
