"""Read-only inventory and explicitly selected, unverified historical imports."""

from __future__ import annotations

import hashlib
import os
import stat
from collections import Counter, defaultdict
from pathlib import Path
from threading import Lock

import networkx as nx

from ..core.errors import BioFlowError, ConflictError, NotFoundError, SafetyError, UsageError
from ..core.fingerprints import file_fingerprint
from ..core.ids import json_digest
from ..core.paths import is_protected, normalize_relpath, resolve_project_path
from ..core.policy import load_policy
from ..core.script_io import SUFFIXES, infer_io
from ..runtime import CONFIG_FILE, STATE_DB, STATE_DIR, Session, find_project_root
from . import index, inventory_watch, plans, scan_review, warm_cache
from .artifacts import artifact_availability, record_artifact
from .review_cache import Latest, cache_key

_baselines = Latest("inventory")
_differences = Latest("inventory")

MAX_BYTES = 512 * 1024
MAX_ENTRIES = 100_000
MAX_DELTA_ENTRIES = 300_000
MAX_SCRIPTS = 1000
MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_HINTS = 20_000
SKIP = {"__pycache__", "node_modules", "venv", "renv", "vendor", "site-packages", "__MACOSX"}


def locate(project: str | None) -> tuple[Path, bool]:
    root = Path(project).expanduser() if project else find_project_root(Path.cwd()) or Path.cwd()
    if not root.is_absolute():
        raise UsageError("--project 必须是绝对路径")
    if not root.is_dir():
        raise NotFoundError("项目目录不存在")
    root = root.resolve()
    if any(
        p.is_symlink() for p in (root / CONFIG_FILE, root / STATE_DIR, root / STATE_DIR / STATE_DB)
    ):
        raise SafetyError("项目配置与状态目录不能是符号链接")
    return root, (root / CONFIG_FILE).is_file() and (root / STATE_DIR / STATE_DB).is_file()


def _valid_name(name):
    return (
        not name.startswith(".")
        and name not in SKIP
        and "\\" not in name
        and name.isprintable()
        and name.strip()
        and not name.endswith(":")
    )


def census(session, *, modules=()):
    """Count arbitrarily large trees without retaining paths or reading contents."""
    selected = set(modules or ())
    if any(normalize_relpath(m) != m or "/" in m for m in selected):
        raise UsageError("请指定一级模块目录名")
    return _inventory(
        session.root,
        session.bundle,
        {m["relpath"]: m for m in session.repo.modules()},
        selected,
        count_only=True,
    )


def _inventory(root, bundle, registered, selected, *, delta=False, watch=None, count_only=False):
    """Only restat paths already seen in this inventory when resolving I/O."""
    modules = []
    files = {}
    excluded_paths = set()
    sources = []
    skipped = Counter()
    entries = 0
    source_bytes = 0

    rules = {}
    totals_seen = Counter(files=0, scripts=0, directories=0, bytes=0)
    pending = selected.copy()

    def exclude(rel):
        if not count_only:
            excluded_paths.add(rel)

    def walk(directory, module, counts, depth, prefix=""):
        nonlocal entries, source_bytes
        if depth > 48:
            raise UsageError("目录层次过深，请缩小扫描范围")
        scope = module["relpath"] if module else None
        if scope not in rules:
            dirs = bundle.applicable_to(module).directories
            excluded = [
                *bundle.protected_paths(module),
                dirs.database,
                bundle.base.directories.database,
            ]
            rules[scope] = dirs, [Path(p).as_posix() for p in excluded]
        dirs, excluded = rules[scope]
        if watch is not None:
            watch.add(directory, prefix, excluded)
        with os.scandir(directory) as children:
            for entry in children:
                entries += 1
                if not count_only and entries > (MAX_DELTA_ENTRIES if delta else MAX_ENTRIES):
                    raise UsageError("扫描条目过多，请用 --module 缩小范围")
                rel = prefix + entry.name
                if not _valid_name(entry.name) or entry.is_symlink() or is_protected(rel, excluded):
                    exclude(rel)
                    skipped["excluded"] += 1
                    continue
                if entry.is_dir(follow_symlinks=False):
                    path = Path(entry.path)
                    if depth == 0 and selected and rel not in selected:
                        continue
                    if os.path.lexists(path / STATE_DIR) or os.path.lexists(path / CONFIG_FILE):
                        exclude(rel)
                        if watch is not None:
                            watch.boundaries.append((path / STATE_DIR, path / CONFIG_FILE))
                        skipped["nested_project"] += 1
                        continue
                    if depth == 0:
                        info = registered.get(rel, {"relpath": rel})
                        if bundle.is_protected(rel, info) or is_protected(
                            rel, [bundle.applicable_to(info).directories.database]
                        ):
                            exclude(rel)
                            skipped["excluded"] += 1
                            continue
                        totals = Counter()
                        walk(path, info, totals, 1, rel + "/")
                        if count_only:
                            totals_seen["directories"] += 1
                            pending.discard(rel)
                            rules.pop(rel, None)
                            continue
                        modules.append(
                            {"path": rel, "registered": rel in registered, "counts": dict(totals)}
                        )
                    else:
                        totals_seen["directories"] += 1
                        walk(path, module, counts, depth + 1, rel + "/")
                elif entry.is_file(follow_symlinks=False) and rel != CONFIG_FILE:
                    meta = entry.stat(follow_symlinks=False)
                    if meta.st_nlink != 1:
                        exclude(rel)
                        skipped["linked"] += 1
                        continue
                    if count_only:
                        totals_seen["files"] += 1
                        totals_seen["bytes"] += meta.st_size
                        totals_seen["scripts"] += (
                            os.path.splitext(entry.name)[1].lower() in SUFFIXES
                        )
                        continue
                    files[rel] = meta if delta else None
                    if delta:
                        continue
                    if Path(rel).suffix.lower() in SUFFIXES:
                        counts["script"] += 1
                        source_bytes += meta.st_size if meta.st_size <= MAX_BYTES else 0
                        sources.append(rel)
                        if len(sources) > MAX_SCRIPTS or source_bytes > MAX_SOURCE_BYTES:
                            raise UsageError("脚本数量或总大小超限，请用 --module 缩小范围")
                    elif module:
                        local = rel.split("/", 1)[1]
                        kind = next(
                            (
                                key
                                for key in ("figure", "table", "result")
                                if local.startswith(getattr(dirs, key) + "/")
                            ),
                            "other",
                        )
                        counts[kind] += 1

    try:
        walk(root, None, Counter(), 0)
    except OSError as exc:
        raise SafetyError("目录不可读或扫描期间发生变化，请检查权限后重试") from exc
    if count_only:
        if pending:
            raise UsageError("所选模块不存在或属于排除目录")
        return {**totals_seen, "skipped": dict(skipped)}
    if delta:
        return files, excluded_paths, {m["path"] for m in modules}
    if selected - {m["path"] for m in modules}:
        raise UsageError("所选模块不存在或属于排除目录")
    return sorted(modules, key=lambda m: m["path"]), files, sorted(sources), dict(skipped)


def _resolve(hint, script, files, source_root=None):
    if not hint.path:
        return None, "dynamic"
    if "://" in hint.path or "\\" in hint.path or hint.path.startswith("~"):
        return None, "unsafe"
    try:
        # This is a lexical translation only. Never stat or open the old root.
        if source_root and hint.path.startswith(source_root + "/"):
            name = normalize_relpath(hint.path[len(source_root) + 1 :])
            return (name, None) if name in files else (None, "missing_or_excluded")
        name = normalize_relpath(hint.path)
    except BioFlowError:
        return None, "unsafe"
    directory = Path(script).parent
    bases = {Path("."), directory, Path(directory.parts[0]) if directory.parts else Path(".")}
    matches = {str(base / name) for base in bases} & files.keys()
    if len(matches) != 1:
        return None, "ambiguous" if matches else "missing_or_excluded"
    return matches.pop(), None


def _inspect(root, rel, files, known, source_root=None):
    script = {"path": rel, "registered": rel in known, "references": [], "unresolved": []}
    path = resolve_project_path(root, rel)
    raw = _source_bytes(path)
    if raw is None:
        return {**script, "skipped": "too_large"}
    script["sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8-sig")
        if "\0" in text:
            raise ValueError
        hints = infer_io(path.suffix, text)
    except (ValueError, SyntaxError, RecursionError, OverflowError):
        return {**script, "skipped": "unsupported_source"}
    for hint in hints:
        target, reason = _resolve(hint, rel, files, source_root)
        base = {"role": hint.role, "line": hint.line}
        if target:
            script["references"].append({**base, "path": target})
        else:
            script["unresolved"].append({**base, "reason": reason})
    return script


def _source_bytes(path):
    if path.lstat().st_size > MAX_BYTES:
        return None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
            raise ConflictError("脚本不是独立普通文件")
        raw = handle.read(MAX_BYTES + 1)
    return raw if len(raw) <= MAX_BYTES else None


def _links(scripts):
    writers = defaultdict(dict)
    readers = defaultdict(dict)
    for s in scripts:
        for r in s["references"]:
            lookup = writers if r["role"] == "output" else readers
            lookup[r["path"]].setdefault(s["path"], r["line"])
    edges = []
    conflicts = []
    for path, producers in sorted(writers.items()):
        if len(producers) > 1:
            conflicts.append(
                {"reason": "multiple_writers", "path": path, "scripts": sorted(producers)}
            )
            continue
        producer, line = next(iter(producers.items()))
        for consumer, in_line in readers[path].items():
            edges.append(
                {
                    "producer": producer,
                    "consumer": consumer,
                    "path": path,
                    "output_line": line,
                    "input_line": in_line,
                }
            )
    graph = nx.DiGraph()
    graph.add_edges_from((e["producer"], e["consumer"]) for e in edges)
    group = {n: i for i, c in enumerate(nx.strongly_connected_components(graph)) for n in c}
    safe = []
    for edge in edges:
        if group[edge["producer"]] == group[edge["consumer"]]:
            conflicts.append({"reason": "cycle", **edge})
        else:
            safe.append(edge)
    return safe, conflicts


def _actions(root, repo, modules, scripts, edges, conflicts, with_runs, chosen):
    actions = {
        "modules": [m["path"] for m in modules if not m["registered"]],
        "runs": [],
        "files": [],
        "dependencies": [],
    }
    if not with_runs:
        return actions
    blocked = {item["path"] for item in conflicts}
    new = {}
    existing = repo.registered_artifact_paths() if repo else set()
    mids = {m["relpath"]: m["id"] for m in repo.modules()} if repo else {}
    for s in scripts:
        path = s["path"]
        if (
            (chosen and path not in chosen)
            or "/" not in path
            or s.get("skipped")
            or s["registered"]
        ):
            continue
        module, local = path.split("/", 1)
        if module in mids and repo.node_by_name(mids[module], local):
            conflicts.append({"reason": "node_exists", "path": path})
            continue
        if path in existing:
            conflicts.append({"reason": "registered_artifact", "path": path})
            continue
        new[path] = s
        actions["runs"].append({"script": path, "module": module, "name": local})
    script_paths = {s["path"] for s in scripts}
    refs = defaultdict(set)
    for path, s in new.items():
        refs[path].add((path, "script"))
        for r in s["references"]:
            target = r["path"]
            if target in existing and target not in blocked:
                conflicts.append({"reason": "registered_artifact", "path": target})
                blocked.add(target)
            if target not in blocked and target not in script_paths:
                refs[target].add((path, r["role"]))
    for path, users in sorted(refs.items()):
        fp = file_fingerprint(resolve_project_path(root, path, must_exist=True))
        actions["files"].append(
            {
                "path": path,
                "fingerprint": fp,
                "refs": [{"script": s, "role": role} for s, role in sorted(users)],
            }
        )
    actions["dependencies"] = [
        e
        for e in edges
        if e["producer"] in new
        and e["consumer"] in new
        and e["path"] in refs
        and e["path"] not in script_paths
    ]
    return actions


def preview(
    root: Path, session: Session | None, *, modules=(), with_runs=False, scripts=(), review=None
):
    selected = set(modules)
    chosen = set(scripts)
    if any(normalize_relpath(m) != m or "/" in m for m in selected):
        raise UsageError("请指定一级模块目录名")
    if chosen and not with_runs:
        raise UsageError("--script 必须与 --with-runs 一起使用")
    if session and session.root != root:
        raise SafetyError("扫描范围与当前项目不一致")
    if (root / CONFIG_FILE).is_symlink():
        raise SafetyError("配置不能是符号链接")
    bundle = load_policy(root)
    repo = session.repo if session else None
    registered = {m["relpath"]: m for m in repo.modules()} if repo else {}
    records, files, sources, skipped = _inventory(root, bundle, registered, selected)
    if chosen - set(sources) or any("/" not in s for s in chosen):
        raise UsageError("所选脚本不在扫描范围内")
    known = repo.registered_script_paths() if repo else set()
    items = []
    total = 0
    try:
        for path in sources:
            item = _inspect(root, path, files, known, bundle.base.directories.source_root)
            total += len(item["references"]) + len(item["unresolved"])
            if total > MAX_HINTS:
                raise UsageError("脚本引用过多，请缩小扫描范围")
            items.append(item)
        dependencies, conflicts = _links(items)
        actions = _actions(root, repo, records, items, dependencies, conflicts, with_runs, chosen)
    except OSError as exc:
        raise ConflictError("文件不可读或扫描期间已变化") from exc
    report = {
        "initialized": session is not None,
        "modules": records,
        "scripts": items,
        "dependencies": dependencies,
        "conflicts": conflicts,
        "skipped": skipped,
        "actions": actions,
        "policy_digest": json_digest(bundle.raw),
    }
    if review is not None:
        return scan_review.select(session, sorted(selected), report, review)
    return report


def scan(
    root: Path,
    session: Session | None,
    *,
    modules=None,
    with_runs=False,
    scripts=None,
    prepare=False,
    format="text",
    review_path=None,
    changes_only=False,
):
    if format not in {"text", "html"}:
        raise UsageError("--format 仅支持 text 或 html")
    if changes_only:
        if prepare or with_runs or scripts or review_path or format != "text":
            raise UsageError("--changes 仅用于只读比较，可用 --module 限定范围")
        return changes(session, modules=modules)
    review = None
    if review_path is not None:
        if modules or scripts or with_runs or format != "text":
            raise UsageError("--review 从清单读取选择，不能和其他选择项或 HTML 导出混用")
        review = scan_review.load_review(review_path)
        modules = review["scope"]
        with_runs = True
    if format == "html":
        if scripts or prepare:
            raise UsageError("HTML 审核页只支持预览，请在页面内选择脚本")
        with_runs = True
    if prepare:
        if session is None:
            raise UsageError("请先执行 bioflow init 后再生成计划")
        if session.interface != "cli" or (not modules and review is None):
            raise SafetyError("登记计划仅可从本地 CLI 显式选择 --module 后生成")
    request = {
        "modules": sorted(set(modules or [])),
        "with_runs": with_runs,
        "scripts": sorted(set(scripts or [])),
    }
    if review is not None:
        request["review"] = review
    revision = session.revision if session else None
    report = preview(root, session, **request)
    if session and session.revision != revision:
        raise ConflictError("扫描期间项目已变化，请重新扫描")
    if format == "html":
        return scan_review.html(root, session, request["modules"], report)
    if not prepare:
        return report
    if not any(report["actions"].values()):
        raise UsageError("所选范围没有可新增的登记项")
    return plans.prepare_plan(
        session, kind="discovery", request=request, plan=report, expected_revision=revision
    )


def _validate_batch(actions):
    """A batch can connect multiple new runs, so validate it independently."""
    scripts = {row["script"] for row in actions["runs"]}
    graph = nx.DiGraph()
    graph.add_edges_from((d["producer"], d["consumer"]) for d in actions["dependencies"])
    if len(scripts) != len(actions["runs"]) or set(graph) - scripts:
        raise ConflictError("批量登记存在重复或未知的运行")
    if not nx.is_directed_acyclic_graph(graph):
        raise ConflictError("批量登记依赖成环")


def apply_discovery(session, repo, tx, plan):
    if plans.approval_blockers(plan, repo.revision()):
        raise ConflictError("登记计划已变化，请重新扫描")
    try:
        current = preview(session.root, session, **plan["request"])
    except BioFlowError as exc:
        raise ConflictError("扫描范围已变化，请重新扫描") from exc
    if {**current, "base_revision": plan["base_revision"]} != plan["plan"]:
        raise ConflictError("目录、依赖或脚本已变化，请重新扫描并核对")
    actions = current["actions"]
    _validate_batch(actions)
    module_ids = []
    for path in actions["modules"]:
        module_ids.append(repo.insert_module(name=path, relpath=path))
    runs = {}
    for item in actions["runs"]:
        mid = repo.module_by_relpath(item["module"])["id"]
        if repo.node_by_name(mid, item["name"]):
            raise ConflictError(
                "同名节点已存在，不能推定其历史版本", details={"node": item["name"]}
            )
        node = repo.insert_node(module_id=mid, logical_name=item["name"])
        script = item["script"]
        runs[script] = repo.insert_run(
            {
                "node_id": node,
                "version": 1,
                "execution_status": "unknown",
                "input_complete": False,
                "script_ref": script,
                "evidence": {"source": "static_discovery", "plan_id": plan["id"]},
            }
        )
    digests = {s["path"]: s.get("sha256") for s in current["scripts"]}
    artifacts = []
    for file in actions["files"]:
        users = file["refs"]
        producer = next((runs[u["script"]] for u in users if u["role"] == "output"), None)
        kind = "output" if producer else users[0]["role"]
        artifact = record_artifact(
            repo,
            root=session.root,
            bundle=session.bundle,
            relpath=file["path"],
            kind=kind,
            ownership="external",
            protected=True,
            producing_run_id=producer,
            require_exists=True,
        )
        if artifact["fingerprint"] != file["fingerprint"]:
            raise ConflictError("登记期间文件已变化，请重新扫描")
        if kind == "script":
            repo.update_artifact(
                artifact["id"],
                fingerprint={
                    **file["fingerprint"],
                    "sha256": digests[file["path"]],
                    "strength": "sha256",
                },
            )
        artifacts.append(artifact["id"])
        for user in users:
            repo.add_ref(runs[user["script"]], artifact["id"], user["role"])
        index.refresh_artifact(tx, artifact["id"])
    pairs = {
        (e["producer"], e["consumer"]): e.get("source", "input") for e in actions["dependencies"]
    }
    for (parent, child), role in sorted(pairs.items()):
        repo.add_dependency(runs[parent], runs[child], role=role)
    for rid in runs.values():
        index.refresh_run(tx, rid)
    return {
        "module_ids": module_ids,
        "run_ids": list(runs.values()),
        "artifact_ids": artifacts,
        "dependency_count": len(pairs),
    }


def page(session, modules, section, offset, limit):
    """Bound MCP output independently of the number of references per script."""
    if section not in {"modules", "scripts", "references", "dependencies", "conflicts", "changes"}:
        raise UsageError("未知的扫描分区")
    if offset < 0 or not 1 <= limit <= 100:
        raise UsageError("offset 必须非负，limit 在 1 到 100 之间")
    if section == "changes":
        rows = _delta(session, modules)["changes"]
        end = offset + limit
        return {
            "section": section,
            "totals": {"changes": len(rows)},
            "items": [dict(row) for row in rows[offset:end]],
            "next_offset": end if end < len(rows) else None,
        }
    report = preview(session.root, session, modules=modules or ())
    rows = {k: report[k] for k in ("modules", "dependencies")}
    rows["conflicts"] = [
        {k: v for k, v in c.items() if k != "scripts"} for c in report["conflicts"]
    ]
    rows["scripts"] = []
    rows["references"] = []
    for script in report["scripts"]:
        rows["scripts"].append(
            {
                "path": script["path"],
                "registered": script["registered"],
                "skipped": script.get("skipped"),
                "resolved": len(script["references"]),
                "unresolved": len(script["unresolved"]),
            }
        )
        for ref in script["references"] + script["unresolved"]:
            rows["references"].append({"script": script["path"], **ref})
    end = offset + limit
    return {
        "section": section,
        "totals": {name: len(items) for name, items in rows.items()},
        "items": rows[section][offset:end],
        "next_offset": end if end < len(rows[section]) else None,
    }


def changes(session, *, modules=None, observer=None):
    """Compare against registered files including existing proofs for bounded text."""
    result = _delta(session, modules, observer=observer)
    return {"changes": [dict(row) for row in result["changes"]], "counts": dict(result["counts"])}


def _delta(session, modules, *, observer=None):
    if session is None:
        raise UsageError("增量检查需要已初始化的项目")
    selected = set(modules or ())
    if any(normalize_relpath(m) != m or "/" in m for m in selected):
        raise UsageError("请指定一级模块目录名")
    revision = session.revision
    registered = {m["relpath"]: m for m in session.repo.modules()}

    def load(watch):
        files, excluded, found = _inventory(
            session.root, session.bundle, registered, selected, delta=True, watch=watch
        )
        if selected - (set(registered) | found):
            raise UsageError("请选择已有模块或已登记模块")
        return files, excluded, found

    def load_baseline():
        saved = warm_cache.live(session, "inventory")
        if saved is not None and all("protected" in item for item in saved.values()):
            return saved
        return session.repo.inventory_baseline()

    baseline = _baselines.read(
        session,
        revision,
        load_baseline,
        allowed=lambda rows: len(rows) <= 100_000,
    )
    scope = (
        frozenset(selected),
        json_digest(session.bundle.raw),
        json_digest(session.policy.model_dump()),
        MAX_SOURCE_BYTES,
        MAX_BYTES,
        MAX_DELTA_ENTRIES,
    )
    stamp = session.db.context_stamp()
    key = (cache_key(session, "inventory", revision, stamp), scope) if stamp else None

    def compare(inventory, dirty=None, previous=None):
        files, excluded, _ = inventory
        # Without missing candidates a change at an unregistered path or an
        # in-place result edit cannot change any previous move pairing.
        if (
            dirty
            and not ({"missing", "moved"} & previous["counts"].keys())
            and all(
                p not in baseline
                or (
                    p in files
                    and baseline[p]["status"] == "present"
                    and baseline[p]["kind"] != "script"
                )
                for p in dirty
            )
        ):
            result = _compare(
                session,
                {p: baseline[p] for p in dirty if p in baseline},
                registered,
                {p: files[p] for p in dirty if p in files},
                excluded,
                selected,
            )
            return _report(
                [row for row in previous["changes"] if row["path"] not in dirty] + result["changes"]
            )
        if len(files) + len(excluded) > 100_000 or dirty:
            return _compare(session, baseline, registered, files, excluded, selected)
        signature = {p: _signature(st) for p, st in files.items()}
        return _differences.read(
            session,
            revision,
            lambda: _compare(session, baseline, registered, files, excluded, selected),
            scope=(scope, excluded, signature),
        )

    if observer is not None:
        result = compare(load(observer))
    else:
        result = inventory_watch.scan(key, load, compare, _valid_name, MAX_DELTA_ENTRIES)
    if session.revision != revision:
        raise ConflictError("登记记录已变化，请重新扫描")
    return result


def _signature(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)


_hashes = {}
_hash_lock = Lock()


def _script_digest(session, path, meta):
    key = (session.root, path, MAX_BYTES, _signature(meta))
    cacheable = not session.db.connection.in_transaction
    with _hash_lock:
        if cacheable and key in _hashes:
            return _hashes[key]
    if Path(path).suffix.lower() not in SUFFIXES:
        return None
    resolved = resolve_project_path(session.root, path)
    raw = _source_bytes(resolved)
    if raw is None:
        return None
    digest = hashlib.sha256(raw).hexdigest()
    if cacheable and _signature(resolved.lstat()) == _signature(meta):
        with _hash_lock:
            if len(_hashes) >= MAX_SCRIPTS * 2:
                _hashes.clear()
            _hashes[key] = digest
    return digest


def _compare(session, baseline, registered, files, excluded, selected):
    rules = {}

    def visible(rel):
        parts = rel.split("/")
        if not parts or not all(_valid_name(p) for p in parts):
            return False
        if selected and parts[0] not in selected:
            return False
        if any("/".join(parts[:i]) in excluded for i in range(1, len(parts) + 1)):
            return False
        if parts[0] not in rules:
            module = registered.get(parts[0], {"relpath": parts[0]})
            bundle = session.bundle
            rules[parts[0]] = [
                *bundle.protected_paths(module),
                bundle.base.directories.database,
                bundle.applicable_to(module).directories.database,
            ]
        return not is_protected(rel, rules[parts[0]])

    active = {
        p: r for p, r in baseline.items() if r["status"] in {"present", "missing"} and visible(p)
    }
    new = {
        p for p in files if p not in baseline and (not selected or p.split("/", 1)[0] in selected)
    }
    missing = active.keys() - files.keys()
    rows = []

    def identity(meta):
        return (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns)

    def registered_id(row):
        return tuple(row["fingerprint"].get(k) for k in ("device", "inode", "size", "mtime_ns"))

    candidates = defaultdict(list)
    for p in missing:
        candidates[registered_id(active[p])].append(p)
    checked = 0
    for p in sorted(files):
        if p not in new and p not in active:
            continue
        observed = identity(files[p])
        if p in active:
            previous = p
        else:
            matches = candidates.get(observed, [])
            if len(matches) != 1:
                rows.append({"status": "added", "path": p})
                continue
            previous = matches[0]
        old = active[previous]
        same = registered_id(old) == observed
        if same and old["kind"] == "script" and old["fingerprint"].get("sha256"):
            checked += files[p].st_size
            if checked > MAX_SOURCE_BYTES:
                raise UsageError("待核对脚本过多，请用 --module 缩小范围")
            try:
                same = _script_digest(session, p, files[p]) == old["fingerprint"]["sha256"]
            except OSError as exc:
                raise ConflictError("核对期间脚本不可读，请重试") from exc
        elif same and old["fingerprint"].get("sha256"):
            # Older cached inventories lack protection flags. Never infer permission.
            _, issue = artifact_availability(session.root, {
                "relpath": p, "storage_status": old["status"],
                "protected": old.get("protected", True), "fingerprint": old["fingerprint"],
            })
            same = issue is None
        if previous != p:
            if same:
                missing.remove(previous)
                rows.append({"status": "moved", "previous_path": previous, "path": p})
            else:
                rows.append({"status": "added", "path": p})
        elif old["status"] == "missing":
            rows.append({"status": "restored", "path": p})
        elif not same:
            rows.append({"status": "modified", "path": p})
    rows.extend({"status": "missing", "path": p} for p in missing)
    return _report(rows)


def _report(rows):
    return {
        "changes": sorted(rows, key=lambda r: r["path"]),
        "counts": dict(Counter(r["status"] for r in rows)),
    }
