"""Read-only, reproducible review of a proposed switch between registered runs."""

import stat

from ..core.errors import BioFlowError, ConflictError
from ..core.fingerprints import metadata
from ..core.ids import json_digest
from ..core.paths import resolve_project_path
from . import claims
from .eligibility import assess_runs
from .workbench import _public_params


def _observation(session, ref):
    try:
        st = resolve_project_path(session.root, ref["relpath"]).lstat()
        return metadata(st) if stat.S_ISREG(st.st_mode) else None
    except (OSError, BioFlowError):
        return None


def _parameters(left, right):
    changes = {}
    for key in sorted(left.keys() | right.keys()):
        sides = {
            k: params[key] for k, params in (("before", left), ("after", right)) if key in params
        }
        if len(sides) != 2 or json_digest(sides["before"]) != json_digest(sides["after"]):
            changes[key] = sides
    return _public_params(changes)


def preview(session, before, after):
    repo = session.repo
    revision = session.revision
    left, right = repo.run(before), repo.run(after)
    if before == after or left["node_id"] != right["node_id"]:
        raise ConflictError("请选择同一节点的两个不同运行版本")
    affected = repo.reachable({before}, upstream=False)
    compared = affected | {after}
    scope = repo.reachable(compared, upstream=True)
    refs = repo.refs_for_runs(scope)
    states = repo.context_page(scope, params=False)
    checks = assess_runs(session, scope, known_refs=refs)
    inputs, outputs = {}, {}
    for rid in sorted(scope):
        for ref in sorted(refs.get(rid, ()), key=lambda r: (r["id"], r["ref_role"])):
            key = ref["id"]
            is_input = ref["ref_role"] in {"script", "input"} or rid not in compared
            group = inputs if is_input else outputs
            if key not in group:
                group[key] = {
                    "artifact_id": key,
                    "path": ref["relpath"],
                    "kind": ref["kind"],
                    "registered": ref["fingerprint"],
                    "observed": _observation(session, ref),
                    "bindings": [],
                }
            group[key]["bindings"].append({"run_id": rid, "role": ref["ref_role"]})

    def order(row):
        return row["kind"] != "script", row["path"], row["artifact_id"]

    def version(run):
        return {
            k: run[k]
            for k in (
                "id",
                "version",
                "node_id",
                "method",
                "execution_status",
                "validation_status",
                "validity",
                "review_status",
            )
        }

    links = []
    for row in claims.current(repo):
        related = [
            {k: x[k] for k in ("id", "run_id", "artifact_id", "relation", "locator")}
            for x in row["links"]
            if x["run_id"] in affected
        ]
        if related:
            links.append(
                {
                    "version_id": row["id"],
                    "text": row["text"],
                    "version": row["version"],
                    "links": related,
                }
            )
    risks = {
        rid: checks[rid]["reasons"]["reusable"]
        for rid in sorted(scope)
        if not checks[rid]["reusable"]
    }
    data = {
        "project_id": session.project_id,
        "base_revision": revision,
        "before": version(left),
        "after": version(right),
        "parameters": _parameters(left["params"], right["params"]),
        "inputs": sorted(inputs.values(), key=order),
        "outputs": sorted(outputs.values(), key=order),
        "affected_runs": sorted(affected),
        "branches": [b for b in repo.branch_page(None, 0, -1) if affected.intersection(b["tips"])],
        "claims": links,
        "risks": risks,
        "unknown_inputs": sorted(
            rid
            for rid, row in states.items()
            if not row["input_complete"] or "inputs_unknown" in risks.get(rid, [])
        ),
        "note": "预计影响仅含登记关系。未登记依赖未知，文件仅核对元数据。未执行切换或重算。",
    }
    if revision != session.revision:
        raise ConflictError("读取提案时项目已变化，请重新预览")
    return {**data, "digest": json_digest(data)}


def redo(session, targets):
    from ..core.redo import required

    revision = session.revision
    repo = session.repo
    goals = set(targets)
    if not goals:
        raise ConflictError("请指定至少一个目标运行")
    for rid in goals:
        repo.run(rid)
    edges = repo.upstream_edges(goals)
    scope = goals | {parent for parent, child in edges}
    refs = repo.refs_for_runs(scope)
    states = repo.context_states(scope)
    checks = assess_runs(session, scope, known_edges=edges, known_refs=refs)
    cached = set()
    unknown = []
    reasons = {}
    for rid in sorted(scope):
        check = checks[rid]
        issues = list(check["reasons"]["reusable"])
        if "inputs_unknown" in issues:
            unknown.append(rid)
        if states[rid]["validation_status"] != "passed":
            issues.append("validation_required")
        if not any(ref["ref_role"] == "output" for ref in refs.get(rid, ())):
            issues.append("output_required")
        if "partial_metadata" in check["reasons"]["formal_evidence"]:
            issues.append("identity_incomplete")
        if not issues:
            cached.add(rid)
        else:
            reasons[rid] = issues
    order, stopped = required(goals, edges, cached)
    if session.revision != revision:
        raise ConflictError("项目已变化，请重新计算重做顺序")
    return {
        "base_revision": revision,
        "targets": sorted(goals),
        "redo": order,
        "reuse": stopped,
        "reasons": {rid: reasons[rid] for rid in order},
        "unknown_inputs": unknown,
        "uncertainties": ["cost_unknown", "alternatives_not_evaluated"]
        + (["inputs_unknown"] if unknown else []),
        "note": "仅按登记的必需边计算。遇校验通过且输出身份匹配的可续用运行停止。缺边、成本和替代路径需人工核对，不保证全局最优。未运行分析。",
    }


def prepare(session, before, after, preview_digest):
    from ..core.errors import SafetyError
    from .plans import prepare_plan

    if session.interface != "cli":
        raise SafetyError("仅允许本机 CLI 冻结提案")
    view = preview(session, before, after)
    if view["digest"] != preview_digest:
        raise ConflictError("提案摘要已变化，请重新预览")
    return prepare_plan(
        session,
        kind="proposal_review",
        request={"before": before, "after": after, "preview_digest": preview_digest},
        plan={"preview": view},
        expected_revision=view["base_revision"],
    )


def authorized(session, plan_id, token):
    from ..core.errors import SafetyError
    from . import plans

    if not token or not plan_id or session.interface != "web":
        raise SafetyError("需指定本地 CLI 已批准的提案")
    auth = plans._validate_token(session, token, expected_plan_id=plan_id)
    plan = session.repo.plan(plan_id)
    if (
        auth["scope"] != "proposal_review"
        or plan["kind"] != auth["scope"]
        or auth["digest"] != plan["digest"]
    ):
        raise SafetyError("此操作不属于浏览器提案审阅")
    if plans.approval_blockers(plan, session.revision):
        raise ConflictError("审阅计划失效")
    request = plan["request"]
    frozen = plan["plan"]["preview"]
    if (
        frozen["project_id"] != session.project_id
        or frozen["base_revision"] + 1 != plan["base_revision"]
    ):
        raise ConflictError("项目或修订不匹配")
    live = preview(session, request["before"], request["after"])
    live.pop("digest")
    # Preparing the plan is the only permitted intervening revision.
    live["base_revision"] = frozen["base_revision"]
    if (
        json_digest(live) != request["preview_digest"]
        or {**live, "digest": request["preview_digest"]} != frozen
    ):
        raise ConflictError("来源已变化，请重新预览")
    return {
        "plan_id": plan_id,
        "revision": plan["base_revision"],
        "digest": plan["digest"],
        "expires_at": plan["expires_at"],
        "preview": frozen,
    }


def record_review(session, plan_id, token, page):
    from ..storage.repositories import Repository

    with session.write() as tx:
        repo = Repository(tx.conn)
        view = authorized(session, plan_id, token)
        if page != {k: view[k] for k in ("plan_id", "revision", "digest")}:
            raise ConflictError("请重新核对当前审阅页")
        repo.consume_token(token)
        repo.update_plan(plan_id, status="applied")
        session.event(
            tx,
            "proposal_reviewed",
            target_type="plan",
            target_id=plan_id,
            payload={"digest": view["digest"], "preview_digest": view["preview"]["digest"]},
        )
    return {"status": "reviewed", "plan_id": plan_id}


def _snapshot(session, plan_id):
    from .plans import plan_digest

    plan = session.repo.plan(plan_id)
    request = plan["request"]
    if (
        plan["kind"] != "proposal_review"
        or plan_digest(plan["kind"], plan["base_revision"], request, plan["plan"]) != plan["digest"]
    ):
        raise ConflictError("审阅提案类型或摘要不符")
    frozen = plan["plan"]["preview"]
    digest = json_digest({k: v for k, v in frozen.items() if k != "digest"})
    events = session.repo.events(target_id=plan_id, limit=-1)
    preparations = [e for e in events if e["action"] == "plan_prepared"]
    reviews = [e for e in events if e["action"] == "proposal_reviewed"]
    if (
        frozen["project_id"] != session.project_id
        or frozen["digest"] != digest
        or request["preview_digest"] != digest
        or len(preparations) != 1
        or preparations[0]["payload"]["digest"] != plan["digest"]
        or len(reviews) > 1
        or (plan["status"] != "withdrawn" and bool(reviews) != (plan["status"] == "applied"))
        or any(
            e["payload"] != {"digest": plan["digest"], "preview_digest": digest} for e in reviews
        )
    ):
        raise ConflictError("审阅事件与冻结快照不一致，请人工核对")
    return plan, frozen, reviews


def _withdrawal(plan, revision):
    return {
        "plan_id": plan["id"],
        "digest": plan["digest"],
        "status": plan["status"],
        "revision": revision,
        "action": "withdraw_proposal",
    }


def replay(session, plan_id):
    revision = session.revision
    plan, frozen, reviews = _snapshot(session, plan_id)
    current = preview(session, plan["request"]["before"], plan["request"]["after"])
    if session.revision != revision:
        raise ConflictError("项目在回放期间变化，请重新读取")
    return {
        "plan_id": plan_id,
        "status": plan["status"],
        "reviews": reviews,
        "reviewed": bool(reviews),
        "historical": frozen,
        "historical_file_contents": "unrecoverable",
        "current": current,
        "changed_fields": sorted(
            k
            for k in frozen.keys() | current.keys()
            if k not in {"digest", "base_revision"} and frozen.get(k) != current.get(k)
        ),
        "withdraw_digest": None
        if plan["status"] == "withdrawn"
        else json_digest(_withdrawal(plan, revision)),
        "note": "仅核对已提交的事件。未保存的历史文件内容不可恢复。撤销仅关闭提案，保留运行和审阅记录。",
    }


def prepare_withdrawal(session, plan_id, digest):
    from ..core.errors import SafetyError
    from .plans import prepare_plan

    if session.interface != "cli":
        raise SafetyError("仅允许本地 CLI 准备撤销提案")
    revision = session.revision
    plan, _, _ = _snapshot(session, plan_id)
    request = _withdrawal(plan, revision)
    if plan["status"] == "withdrawn" or json_digest(request) != digest:
        raise ConflictError("提案状态或撤销摘要不符，请重新回放")
    return prepare_plan(
        session,
        kind="proposal_withdrawal",
        request=request,
        plan={"preserve": ["runs", "reviews", "files"]},
        expected_revision=revision,
    )


def apply_withdrawal(session, repo, tx, withdrawal):
    from .plans import plan_digest

    request = withdrawal["request"]
    proposal, _, reviews = _snapshot(session, request["plan_id"])
    if (
        proposal["status"] == "withdrawn"
        or request != _withdrawal(proposal, session.revision - 1)
        or withdrawal["digest"]
        != plan_digest(withdrawal["kind"], withdrawal["base_revision"], request, withdrawal["plan"])
    ):
        raise ConflictError("撤销计划或原提案已变化")
    repo.update_plan(proposal["id"], status="withdrawn")
    session.event(
        tx,
        "proposal_withdrawn",
        target_type="plan",
        target_id=proposal["id"],
        payload={"withdrawal_id": withdrawal["id"], "digest": proposal["digest"]},
    )
    return {"proposal_id": proposal["id"], "status": "withdrawn", "reviewed": bool(reviews)}
