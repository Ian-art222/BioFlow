"""Read-only decisions from registered dependencies and live file proofs."""

from graphlib import CycleError, TopologicalSorter

from ..core.state_rules import run_eligibility
from ..runtime import Session
from .artifacts import artifact_availability, reuse_issue


def script_issue(run, refs, availability):
    """A path alone cannot prove what script version executed."""
    if not run.get("script_ref"):
        return None
    scripts = [ref for ref in refs if ref["ref_role"] == "script"]
    if len(scripts) != 1 or scripts[0]["relpath"] != run["script_ref"]:
        return "script_binding_unknown"
    return reuse_issue(scripts[0], availability[scripts[0]["id"]])


def assess_runs(
    session: Session,
    ids: set[str],
    *,
    availability=None,
    known_refs=None,
    known_edges=None,
    include_sources=True,
) -> dict[str, dict]:
    """Check a union of ancestor subgraphs once per request, including shared files."""
    if not ids:
        return {}
    repo = session.repo
    edges = repo.upstream_edges(ids) if known_edges is None else known_edges
    parents = {rid: set() for rid in ids}
    for parent, child in edges:
        parents.setdefault(child, set()).add(parent)
        parents.setdefault(parent, set())
    sorter = TopologicalSorter(parents)
    try:
        sorter.prepare()
    except CycleError:
        # The healthy components remain usable for diagnostics on a damaged graph.
        pass
    order = []
    while sorter.is_active():
        ready = sorter.get_ready()
        order.extend(ready)
        sorter.done(*ready)

    states = repo.context_states(set(parents))
    refs = dict(known_refs or {})
    refs.update(repo.refs_for_runs(set(parents) - refs.keys()))
    if availability is None:
        availability = {}
    results = {}
    # Propagate a bit per node. Expanding every ancestor set in a long
    # chain of unverified runs made even a boolean dashboard quadratic.
    blocked = set()
    direct = set()
    input_sources = {}
    for rid in order:
        run = states.get(rid)
        if not run:
            direct.add(rid)
            blocked.add(rid)
            continue
        inherited = set()
        issues = []
        formal = []
        has_output = False
        items = refs.get(rid, [])
        for ref in items:
            aid = ref["id"]
            if aid not in availability:
                availability[aid] = artifact_availability(session.root, ref)
            reason = reuse_issue(ref, availability[aid])
            if reason:
                if ref["ref_role"] == "input" and ref.get("producing_run_id") in parents[rid]:
                    inherited.add(ref["producing_run_id"])
                else:
                    issues.append(reason)
            elif ref["ref_role"] in {"output", "evidence"}:
                has_output = True
            if any((ref["fingerprint"] or {}).get(k) is None for k in ("device", "inode")):
                formal.append("partial_metadata")
            producer = ref.get("producing_run_id")
            if ref["ref_role"] == "input" and producer and producer not in parents[rid]:
                issues.append("inputs_unknown")
        if script_issue(run, items, availability) or run["evidence"].get("script_version_unproven"):
            issues.append("script_version_unproven")
        if inherited and include_sources:
            input_sources[rid] = inherited
        if inherited or not blocked.isdisjoint(parents[rid]):
            issues.append("upstream_needs_review")
        if any(
            parent not in results or not results[parent]["formal_evidence"]
            for parent in parents[rid]
        ):
            formal.append("upstream_evidence_incomplete")
        result = run_eligibility(
            run,
            scope="dependencies",
            has_output=has_output,
            issues=tuple(issues),
            evidence_issues=tuple(formal),
        )
        if not result["reusable"]:
            blocked.add(rid)
        if any(reason != "upstream_needs_review" for reason in result["reasons"]["reusable"]):
            direct.add(rid)
        results[rid] = result

    if include_sources:
        for rid in ids.intersection(results):
            sources = set(input_sources.get(rid, ()))
            seen = set()
            pending = list(parents[rid] & blocked)
            while pending:
                ancestor = pending.pop()
                if ancestor in seen:
                    continue
                seen.add(ancestor)
                if ancestor in direct:
                    sources.add(ancestor)
                sources.update(input_sources.get(ancestor, ()))
                pending.extend(parents[ancestor] & blocked)
            results[rid]["review_sources"] = sorted(sources)
    for rid in ids.intersection(states).difference(results):
        results[rid] = run_eligibility(states[rid], scope="index", issues=("dependency_cycle",))
        if include_sources:
            results[rid]["review_sources"] = []
    return {rid: results[rid] for rid in ids if rid in results}
