"""Single-file trace packages. Only explicit structural fields leave the project."""

import json
from graphlib import CycleError, TopologicalSorter

from pydantic import RootModel

from .. import __version__
from ..core.errors import ConflictError, UsageError
from ..core.ids import json_digest
from .artifacts import artifact_availability
from .local_json import MAX_JSON, read_json


class Package(RootModel[dict]):
    pass


def mapping(manifest):
    def ref(key):
        return {"@id": key}

    graph = [
        {
            "@id": "ro-crate-metadata.json",
            "@type": "CreativeWork",
            "about": ref("./"),
            "conformsTo": ref("https://w3id.org/ro/crate/1.1"),
        },
        {
            "@id": "./",
            "@type": "Dataset",
            "name": "BioFlow provenance",
            "hasPart": [ref("manifest.json")],
            "mentions": [ref("#" + step["id"]) for step in manifest["steps"]],
        },
        {
            "@id": "manifest.json",
            "@type": "File",
            "encodingFormat": "application/json",
            "sha256": json_digest(manifest),
        },
    ]
    for step in manifest["steps"]:
        graph.append(
            {
                "@id": "#" + step["id"],
                "@type": "CreateAction",
                "object": [ref("#" + rid) for rid in step["parents"]],
                "result": [
                    ref("#" + a["artifact_id"])
                    for a in step["references"]
                    if a["role"] in {"output", "evidence"}
                ],
            }
        )
    graph.extend(
        {"@id": "#" + a["id"], "@type": "CreativeWork", "identifier": a["id"]}
        for a in manifest["external"]
    )
    return {"@context": "https://w3id.org/ro/crate/1.1/context", "@graph": graph}


def _summary(value):
    return {"count": len(value), "digest": json_digest(value)}


def _link(link):
    loc = link["locator"]
    locator = {f"{key}_digest": json_digest(val) for key, val in loc.items() if key != "number"}
    if number := loc.get("number"):
        locator["number"] = {
            key: val if key in {"places", "rounding"} else json_digest(val)
            for key, val in number.items()
        }
    return {
        **{key: link[key] for key in ("id", "relation", "run_id", "run_version", "artifact_id")},
        "fingerprint_digest": json_digest(link["fingerprint"]),
        "locator": locator,
    }


def build(session, version_id):
    repo = session.repo
    revision = session.revision
    row = repo.claim(version_id)
    targets = {link["run_id"] for link in row["links"]}
    parents = {rid: [] for rid in sorted(repo.reachable(targets, upstream=True))}
    for a, b in sorted(repo.upstream_edges(targets)):
        parents[b].append(a)
    runs = {r["id"]: r for r in repo.runs(ids=sorted(parents))}
    refs = repo.refs_for_runs(set(parents))
    steps = []
    external = {}
    try:
        ordered = list(TopologicalSorter(parents).static_order())
    except CycleError as exc:
        raise ConflictError("依赖存在环，无法导出") from exc
    for rid in ordered:
        run = runs[rid]
        step = {
            key: run[key]
            for key in (
                "id",
                "version",
                "node_id",
                "execution_status",
                "validation_status",
                "validity",
                "review_status",
                "input_complete",
            )
        }
        step.update(
            parents=parents[rid],
            method_digest=json_digest(run["method"]),
            parameters=_summary(run["params"]),
            environment=_summary(run["env"]),
            references=[],
        )
        for a in sorted(refs.get(rid, []), key=lambda a: (a["id"], a["ref_role"])):
            aid = a["id"]
            step["references"].append({"artifact_id": aid, "role": a["ref_role"]})
            if aid not in external:
                _, issue = artifact_availability(session.root, a)
                external[aid] = {
                    "id": aid,
                    "kind": a["kind"],
                    "included": False,
                    "fingerprint_digest": json_digest(a["fingerprint"]),
                    "issue": issue,
                    "storage_status": a["storage_status"],
                }
        steps.append(step)
    slots = {value: i for i, value in enumerate(row["scope"])}
    manifest = {
        "format": "bioflow-trace-1",
        "software": __version__,
        "revision": revision,
        "target": {
            "id": row["id"],
            "version": row["version"],
            "scope_count": len(slots),
            "text_digest": json_digest(row["text"]),
            "review_status": row["review_status"],
        },
        "steps": steps,
        "external": list(external.values()),
        "links": [{**_link(x), "scope_slots": sorted({slots[k] for k in x["scope"] if k in slots})} for x in row["links"]],
        "omissions": [
            "source_files",
            "paths",
            "claim_text",
            "free_text",
            "parameter_values",
            "environment_values",
            "commands",
        ],
        "unknown_inputs": [s["id"] for s in steps if not s["input_complete"]],
    }
    if session.revision != revision:
        raise ConflictError("导出期间项目变化")
    data = {"manifest": manifest, "ro-crate-metadata.json": mapping(manifest)}
    data["checksums"] = {key: json_digest(value) for key, value in data.items()}
    verify(data)
    # Bound both CLI serializations, including the standard envelope.
    envelope = {
        "ok": True,
        "data": data,
        "project_id": session.project_id,
        "revision": revision,
        "warnings": [],
        "error": None,
    }
    if len(json.dumps(envelope, ensure_ascii=False, indent=2).encode()) + 1 > MAX_JSON:
        raise UsageError("证据包超过 16 MiB")
    return data


def _check(value):
    if not value:
        raise UsageError("证据包校验和、结构或内部引用不一致")


def verify(data):
    try:
        manifest = data["manifest"]
        crate = data["ro-crate-metadata.json"]
        _check(set(data) == {"manifest", "ro-crate-metadata.json", "checksums"})
        _check(
            data["checksums"]
            == {"manifest": json_digest(manifest), "ro-crate-metadata.json": json_digest(crate)}
        )
        _check(manifest["format"] == "bioflow-trace-1" and crate == mapping(manifest))
        _check(manifest["target"]["id"] and manifest["omissions"] and manifest["links"])
        size = manifest["target"].get("scope_count")
        for link in manifest["links"]:
            if size is None:
                _check("scope_slots" not in link)
            else:
                indices = link["scope_slots"]
                _check(type(size) is int and size >= 0 and indices == sorted(set(indices))
                       and all(type(i) is int and 0 <= i < size for i in indices))
        external = {x["id"]: x for x in manifest["external"]}
        _check(
            len(external) == len(manifest["external"])
            and all(x["included"] is False and "issue" in x for x in external.values())
        )
        steps = {}
        used = set()
        for step in manifest["steps"]:
            rid = step["id"]
            _check(
                rid not in steps and rid not in external and set(step["parents"]) <= steps.keys()
            )
            steps[rid] = step
            used.update(r["artifact_id"] for r in step["references"])
        _check(used == external.keys())
        _check(
            manifest["unknown_inputs"]
            == [row["id"] for row in steps.values() if not row["input_complete"]]
        )
        _check(len({link["id"] for link in manifest["links"]}) == len(manifest["links"]))
        scoped = set()
        for link in manifest["links"]:
            _check(link["locator"]["section_digest"] and link["id"])
            step = steps[link["run_id"]]
            scoped.add(step["id"])
            aid = link["artifact_id"]
            _check(
                link["run_version"] == step["version"]
                and link["fingerprint_digest"] == external[aid]["fingerprint_digest"]
            )
            _check(
                any(
                    r["artifact_id"] == aid and r["role"] in {"output", "evidence"}
                    for r in step["references"]
                )
            )
        for rid in reversed(steps):
            if rid in scoped:
                scoped.update(steps[rid]["parents"])
        _check(scoped == steps.keys())
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError) as exc:
        raise UsageError("证据包内部记录无效") from exc
    return {
        "verified": True,
        "scope_mapping": "known" if size is not None else "unknown",
        "recomputable": False,
        "external_count": len(external),
        "issues": [
            {"id": a["id"], "issue": a["issue"]} for a in external.values() if a.get("issue")
        ],
        "omissions": manifest["omissions"],
        "steps": len(steps),
    }


def verify_file(path):
    data = read_json(path, Package, label="离线证据包")
    if data.get("ok") is True and set(data) == {
        "ok",
        "data",
        "project_id",
        "revision",
        "warnings",
        "error",
    }:
        data = data["data"]
    return verify(data)
