"""Versioned assertions for review. Argument links never add computational edges."""

from ..core.errors import ConflictError, UsageError
from ..core.ids import json_digest, new_id
from ..core.models import ClaimSpec
from ..storage.repositories import Repository


def current(repo):
    rows = repo.claims()
    superseded = {row["supersedes_id"] for row in rows}
    return [row for row in rows if row["id"] not in superseded]


def for_artifact(session, artifact_id):
    session.repo.artifact(artifact_id)
    return [
        row
        for row in current(session.repo)
        if any(link["artifact_id"] == artifact_id for link in row["links"])
    ]


def register(session, spec: ClaimSpec):
    with session.write() as tx:
        repo = Repository(tx.conn)
        previous = None
        if spec.supersedes_id:
            previous = repo.claim(spec.supersedes_id)
            if not any(r["id"] == previous["id"] for r in current(repo)):
                raise ConflictError("陈述已有新版本，请先核对最新内容")
        runs = repo.context_page({link.run_id for link in spec.links}, params=False)
        refs = repo.refs_for_runs(set(runs))
        links = []
        seen = set()
        for item in spec.links:
            aid, rid = item.artifact_id, item.run_id
            artifact = next(
                (
                    a
                    for a in refs.get(rid, [])
                    if a["id"] == aid and a["ref_role"] in {"output", "evidence"}
                ),
                None,
            )
            if not artifact:
                raise ConflictError("证据必须是所指运行登记的输出或证据")
            link = item.model_dump(mode="json", exclude_none=True)
            digest = json_digest(link)
            if digest in seen:
                raise UsageError("同一陈述版本内的证据链接重复")
            seen.add(digest)
            links.append(
                {
                    **link,
                    "id": new_id(),
                    "run_version": runs[rid]["version"],
                    "node_id": runs[rid]["node_id"],
                    "fingerprint": artifact["fingerprint"],
                }
            )
        key = new_id()
        evidence = {
            "claim_id": previous["claim_id"] if previous else key,
            "version": previous["version"] + 1 if previous else 1,
            "supersedes_id": spec.supersedes_id,
            "scope": spec.scope,
            "links": links,
            "author": session.actor,
        }
        row = repo.insert_claim(key, spec.text, evidence)
        session.event(
            tx,
            "claim_registered",
            target_type="claim",
            target_id=key,
            payload={
                "claim_id": row["claim_id"],
                "version": row["version"],
                "supersedes_id": spec.supersedes_id,
            },
        )
        return row


def scope_gaps(row):
    """Only an explicit supporting scope covers a declared item."""
    covered = {
        label for link in row["links"] if link["relation"] == "supports" for label in link["scope"]
    }
    return sorted(set(row["scope"]) - covered)


def scope_coverage(session, row):
    """Keep recorded support separate from live and formal support."""
    from . import numbers
    from .eligibility import assess_runs

    checks = assess_runs(session, {link["run_id"] for link in row["links"]})
    usable, formal = set(), set()
    for link in row["links"]:
        check = checks.get(link["run_id"], {})
        if link["relation"] != "supports" or not check.get("reusable"):
            continue
        if link["fingerprint"] != session.repo.artifact(link["artifact_id"])["fingerprint"]:
            continue
        if link["locator"].get("number") and numbers.verify(session, link)["status"] != "match":
            continue
        usable.update(link["scope"])
        if check["formal_evidence"]:
            formal.update(link["scope"])
    return {"scope_gaps": scope_gaps(row),
            "usable_scope_gaps": sorted(set(row["scope"]) - usable),
            "formal_scope_gaps": sorted(set(row["scope"]) - formal)}
