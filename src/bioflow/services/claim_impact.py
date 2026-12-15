"""Review suggestions from registered provenance, never automatic scientific decisions."""

from pathlib import PurePosixPath

from . import claims, numbers
from .eligibility import assess_runs


def _identity(ref):
    yield ("path", ref["relpath"])
    fp = ref["fingerprint"]
    if fp.get("device") is not None and fp.get("inode") is not None:
        yield ("file", fp["device"], fp["inode"])


def _sources(repo, runs):
    scope = repo.reachable(runs, upstream=True)
    refs = repo.refs_for_runs(scope)
    files = {key for group in refs.values() for ref in group for key in _identity(ref)}
    return scope, files


def _support(session, links, changed):
    repo = session.repo
    scope, files = _sources(repo, changed)
    remaining = [
        link for link in links if link["run_id"] not in scope and link["relation"] == "supports"
    ]
    checks = assess_runs(session, {x["run_id"] for x in remaining})
    independent, formal = [], []
    for link in remaining:
        rid = link["run_id"]
        if not checks.get(rid, {}).get("reusable"):
            continue
        other, refs = _sources(repo, {rid})
        if scope & other or files & refs:
            continue
        if link["locator"].get("number") and numbers.verify(session, link)["status"] != "match":
            continue
        independent.append(link["id"])
        if checks[rid]["formal_evidence"]:
            formal.append(link["id"])
    return independent, formal


def affected_claims(session, trace):
    if not trace["via"]:
        return []
    repo = session.repo
    rows = []
    for row in claims.current(repo):
        affected = []
        for link in row["links"]:
            rid = link["run_id"]
            if rid not in trace["via"]:
                continue
            artifact = repo.artifact(link["artifact_id"])
            path = artifact["relpath"]
            sources = repo.reachable({rid}, upstream=True)
            changed = []
            for file in trace["files"]:
                original = file.get("previous_path", file["path"])
                if original == path or any(
                    ref["run_id"] in sources
                    and (ref["run_id"] != rid or ref["role"] not in {"output", "evidence"})
                    for ref in file["references"]
                ):
                    changed.append(original)
            if not changed:
                continue
            suffix = PurePosixPath(path).suffix.lower()
            kind = "artifact"
            if suffix in {".csv", ".tsv"}:
                kind = "table"
            elif artifact["kind"] == "figure" or suffix in {
                ".svg",
                ".png",
                ".pdf",
                ".jpg",
                ".tif",
                ".tiff",
            }:
                kind = "figure"
            affected.append(
                dict(
                    link_id=link["id"],
                    run_id=rid,
                    version=link["run_version"],
                    relation=link["relation"],
                    artifact_id=link["artifact_id"],
                    kind=kind,
                    panel=link["locator"].get("panel"),
                    changed_paths=sorted(set(changed)),
                    numeric_change="unknown",
                )
            )
        if affected:
            independent, formal = _support(
                session, row["links"], {item["run_id"] for item in affected}
            )
            rows.append(
                dict(
                    version_id=row["id"],
                    claim_id=row["claim_id"],
                    version=row["version"],
                    affected=affected,
                    independent_support=independent,
                    formal_support=formal,
                    needs_review=True,
                    **claims.scope_coverage(session, row),
                )
            )
    return rows
