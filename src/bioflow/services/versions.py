"""Opt-in result groups. A node is a series, a run is one immutable edition."""

import hashlib
import os
import stat
from pathlib import Path

from ..core.errors import ConflictError, NotFoundError, SafetyError, UsageError
from ..core.fingerprints import fingerprint_matches
from ..core.ids import json_digest, new_id
from ..core.paths import resolve_project_path
from . import cleanup, plans
from .artifacts import digest_allowed


def _index(repo, *, switches=None):
    groups, current = {}, {}
    for event in repo.version_events():
        rid = event["target_id"]
        data = event["payload"]
        node = data["node_id"]
        if event["action"] == "version_added":
            groups[rid] = dict(data, reason=event["reason"], created_at=event["created_at"])
        if event["action"] == "version_selected" and switches is not None:
            switches[data["plan_id"]] = rid
        if event["action"] == "version_selected" or node not in current:
            current[node] = rid
            groups[rid]["selected"] = event["revision"]
    return groups, current


def finish_hint(session, run):
    groups, current = _index(session.repo)
    return {
        "current_run_id": current.get(run["node_id"]),
        "registered": run["id"] in groups,
        "next": "bioflow version list"
        if run["id"] in groups
        else f'bioflow version add {run["id"]} --reason "填写本版改动"',
    }


def current_files(repo, switching_from=None):
    groups, current = _index(repo)
    return {
        aid
        for rid in current.values()
        if rid != switching_from
        for aid in groups[rid]["artifact_ids"]
    }


def _group(session, rid):
    groups, current = _index(session.repo)
    if rid not in groups:
        raise NotFoundError("未登记该成果版本，请先执行 version add")
    return groups[rid], groups, current


def _source(session, a):
    rel = a["relpath"]
    module = session.repo.module_by_relpath(rel.split("/")[0])
    fp = a["fingerprint"]
    if (
        a["protected"]
        or a["ownership"] != "owned"
        or session.is_protected(rel, module)
        or not digest_allowed(Path(rel), a["kind"], fp.get("size"))
        or not fp.get("sha256")
    ):
        raise SafetyError(f"文件受保护或缺少可核验的登记摘要：{rel}")
    path = resolve_project_path(session.root, rel)
    if a["storage_status"] == "archived":
        op = cleanup._archive_operation(session.repo, a["id"])
        if not op or op["old_relpath"] != rel:
            raise ConflictError("归档来源无法确认")
        path = resolve_project_path(session.root, op["archive_relpath"], allow_metadata=True)
        if session.root / cleanup.TRASH_DIR not in path.parents:
            raise SafetyError("归档路径越界")
    elif a["storage_status"] != "present":
        raise ConflictError(f"文件不可用：{rel}")
    if (
        not path.is_file()
        or path.stat().st_nlink != 1
        or not fingerprint_matches(fp, path, strong=True)
    ):
        raise ConflictError(f"文件缺失、共享硬链接或指纹变化：{rel}")
    return path


def _verify(session, rid, group):
    run = session.repo.run(rid)
    if (
        run["execution_status"] != "succeeded"
        or run["validity"] == "invalidated"
        or run["review_status"] == "rejected"
    ):
        raise ConflictError("目标运行未成功、已失效或已被否决")
    archived = []
    for aid in group["artifact_ids"]:
        a = session.repo.artifact(aid)
        if a["producing_run_id"] != rid:
            raise ConflictError("成果归属改变")
        _source(session, a)
        if a["storage_status"] == "archived":
            archived.append(aid)
    return archived


def add(session, rid, *, reason, files=None):
    """Register the group only. No move or scientific approval is implied."""
    if not reason.strip() or len(reason) > 500:
        raise UsageError("请提供 1 至 500 字的版本说明")
    repo = session.repo
    with session.write() as tx:
        groups, current = _index(repo)
        if rid in groups:
            raise ConflictError("该运行已经登记为成果版本")
        run = repo.run(rid)
        node = run["node_id"]
        outputs = [
            a
            for a in repo.refs_of_run(rid)
            if a["ref_role"] == "output"
            and a["kind"] in {"figure", "output", "table"}
            and a["producing_run_id"] == rid
        ]
        if files:
            outputs = [a for a in outputs if a["relpath"] in files]
            if set(files) != {a["relpath"] for a in outputs}:
                raise UsageError("--file 只能选择此次运行的已登记输出")
        if not outputs or len({a["relpath"] for a in outputs}) != len(outputs):
            raise UsageError("请指定路径唯一的已登记输出")
        for a in outputs:
            if any(
                b["id"] != a["id"] and b["storage_status"] == "present"
                for b in repo.artifacts(relpath=a["relpath"])
            ):
                raise ConflictError("路径被其他版本占用，请为每一版使用独立文件名")
        data = {
            "node_id": node,
            "version": run["version"],
            "artifact_ids": [a["id"] for a in outputs],
        }
        if _verify(session, rid, data):
            raise ConflictError("仅能登记在原位的文件")
        session.event(
            tx,
            "version_added",
            target_type="result_version",
            target_id=rid,
            reason=reason.strip(),
            payload=data,
        )
        preview = switch(session, rid) if node in current else None
    return {"run_id": rid, "current": node not in current, "preview": preview}


def history(session):
    revision = session.revision
    switches = {}
    groups, current = _index(session.repo, switches=switches)
    rows = []
    moves = session.repo.latest_archives()
    members = {aid for group in groups.values() for aid in group["artifact_ids"]}
    artifacts = session.repo.artifacts_by_id(members)
    for rid, group in reversed(groups.items()):
        node = session.repo.node(group["node_id"])
        module = session.repo.module(node["module_id"])
        files = [artifacts[aid] for aid in group["artifact_ids"]]
        archived = [a for a in files if a["storage_status"] == "archived"]
        latest = max(
            (moves[a["id"]] for a in archived if a["id"] in moves),
            key=lambda op: op["rowid"],
            default={},
        )
        target = groups.get(switches.get(latest.get("plan_id")))
        archive_reason = None
        if target:
            archive_reason = f"切换至 V{target['version']} · {target['reason']}"
        elif archived:
            archive_reason = "文件归档"
        png = next(
            (
                a["id"]
                for a in files
                if a["kind"] == "figure"
                and a["storage_status"] in {"archived", "present"}
                and a["relpath"].lower().endswith(".png")
            ),
            None,
        )
        rows.append(
            {
                **group,
                "module": module["relpath"],
                "run_id": rid,
                "name": node["logical_name"],
                "current": current[node["id"]] == rid,
                "archived": len(archived),
                "png_id": png,
                "archived_at": latest.get("updated_at"),
                "archive_reason": archive_reason,
                "archived_bytes": sum(a["size_bytes"] or 0 for a in archived),
                "files": [
                    {k: a[k] for k in ("id", "relpath", "storage_status", "size_bytes")}
                    for a in files
                ],
            }
        )
    other = [
        {
            "id": a["id"],
            "relpath": a["relpath"],
            "size_bytes": a["size_bytes"],
            "archived_at": moves.get(a["id"], {}).get("updated_at"),
        }
        for a in session.repo.artifacts(storage_status="archived")
        if a["id"] not in members
    ]
    if revision != session.revision:
        raise ConflictError("版本列表在查询期间已变化，请刷新")
    return {"versions": rows, "other": other, "revision": revision}


def png_preview(session, aid):
    groups, _ = _index(session.repo)
    if not any(aid in group["artifact_ids"] for group in groups.values()):
        raise NotFoundError("未登记预览")
    a = session.repo.artifact(aid)
    if a["kind"] != "figure" or not a["relpath"].lower().endswith(".png"):
        raise SafetyError("仅提供 PNG 预览")
    path = _source(session, a)
    fp = a["fingerprint"]
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or (info.st_dev, info.st_ino) != (fp["device"], fp["inode"])
        ):
            raise ConflictError("预览文件身份变化")
        data = stream.read(fp["size"] + 1)
    if (
        not data.startswith(b"\x89PNG\r\n\x1a\n")
        or hashlib.sha256(data).hexdigest() != fp["sha256"]
    ):
        raise ConflictError("PNG 预览无效")
    return data


def recycle(session, rid, *, prepare=False):
    group, _, current = _group(session, rid)
    if current[group["node_id"]] == rid:
        raise SafetyError("请先切换到其他版本，不能直接回收当前版本")
    operation = cleanup.prepare_archive if prepare else cleanup.collect_archive_candidates
    return operation(session, run_ids=[rid], artifact_ids=set(group["artifact_ids"]))


def inspect_action(session, action, rid):
    if action == "artifact":
        return cleanup.preview_restore(session, [rid])
    operation = {"recycle": recycle, "restore": restore, "switch": switch}[action]
    return operation(session, rid)


def restore(session, rid, *, prepare=False):
    group, _, _ = _group(session, rid)
    ids = [
        aid
        for aid in group["artifact_ids"]
        if session.repo.artifact(aid)["storage_status"] == "archived"
    ]
    if not ids:
        raise ConflictError("此版本没有可还原文件")
    for aid in ids:
        _source(session, session.repo.artifact(aid))
    preview = cleanup.preview_restore(session, ids)
    if not prepare:
        return preview
    if preview["conflicts"]:
        raise ConflictError("原路径已被占用，拒绝覆盖")
    return cleanup.prepare_restore(session, ids)


def switch(session, rid, *, keep=1, prepare=False):
    revision = session.revision
    if keep < 0:
        raise UsageError("--keep 必须为非负数，0 表示全部保留")
    group, groups, current = _group(session, rid)
    node = group["node_id"]
    restored = _verify(session, rid, group)
    restore_preview = cleanup.preview_restore(session, restored)
    previous = sorted(
        (r for r, g in groups.items() if g["node_id"] == node and r != rid and "selected" in g),
        key=lambda r: groups[r]["selected"],
        reverse=True,
    )
    archive, blocked, runs = [], [], []
    for old in previous[keep - 1 :] if keep else []:
        selected = {
            aid
            for aid in groups[old]["artifact_ids"]
            if session.repo.artifact(aid)["storage_status"] == "present"
        }
        if not selected:
            continue
        review = cleanup.collect_archive_candidates(
            session, run_ids=[old], artifact_ids=selected, switching_from=current[node]
        )
        archive.extend(review["candidates"])
        blocked.extend(review["blocked"])
        if review["candidates"]:
            runs.append(old)
    preview = {
        "run_id": rid,
        "previous": current[node],
        "keep": keep,
        "restore": restore_preview["items"],
        "conflicts": restore_preview["conflicts"],
        "archive": archive,
        "blocked": blocked,
        "estimated_bytes": sum(item["size_bytes"] for item in archive),
    }
    if not prepare:
        return preview
    if preview["conflicts"]:
        raise ConflictError("还原位置被占用，拒绝切换")
    if archive and not session.policy.cleanup.archive_enabled:
        raise SafetyError("归档已关闭，可用 --keep 0 保留全部版本")
    if current[node] == rid and not archive and not restored:
        raise ConflictError("已经是当前版本，且没有文件需要移动")
    batch = new_id()
    moves = [
        dict(
            a,
            archive_relpath=f"{cleanup.TRASH_DIR}/{batch}/{a['artifact_id']}/{Path(a['relpath']).name}",
        )
        for a in archive
    ]
    body = {
        **preview,
        "items": preview["restore"] + moves,
        "restore_ids": restored,
        "policy_digest": json_digest(session.bundle.raw),
    }
    plan = plans.prepare_plan(
        session,
        kind="version_switch",
        request={"run_ids": sorted(set(runs)), "branches": []},
        plan=body,
        expected_revision=revision,
    )
    return {"preview": preview, "plan": plan}


def apply_switch(session, plan):
    body = plan["plan"]
    preview = switch(session, body["run_id"], keep=body["keep"])
    if any(body[k] != v for k, v in preview.items()):
        raise ConflictError("版本范围或文件已变化，请重新预览")
    if not body["items"]:
        with session.write() as tx:
            cleanup._claim_plan(session.repo, plan)
            select(session, tx, plan)
            session.repo.update_plan(plan["id"], status="applied")
            session.event(tx, "version_switch_finished", target_type="plan", target_id=plan["id"])
        return {"plan_id": plan["id"], "status": "applied", "transferred": []}
    return cleanup._transfer(session, plan, restore=False)


def check_target(session, plan):
    rid = plan["plan"]["run_id"]
    group, _, current = _group(session, rid)
    if current[group["node_id"]] != plan["plan"]["previous"]:
        raise ConflictError("当前版本已变更，无法继续先前切换")
    if _verify(session, rid, group):
        raise ConflictError("目标版本尚未完整还原")
    return rid, group


def select(session, tx, plan):
    rid, group = check_target(session, plan)
    session.event(
        tx,
        "version_selected",
        target_type="result_version",
        target_id=rid,
        payload={"node_id": group["node_id"], "plan_id": plan["id"]},
    )
