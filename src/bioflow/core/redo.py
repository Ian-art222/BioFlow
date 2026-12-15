"""Required inputs only, treating verified checkpoints as terminal results."""

from graphlib import CycleError, TopologicalSorter

from .errors import ConflictError


def required(targets, edges, cached):
    parents = {}
    for parent, child in sorted(edges):
        parents.setdefault(child, []).append(parent)
    pending = list(sorted(targets))
    stopped = set()
    graph = {}
    while pending:
        rid = pending.pop()
        if rid in cached:
            stopped.add(rid)
        elif rid not in graph:
            graph[rid] = parents.get(rid, [])
            pending.extend(graph[rid])
    try:
        order = TopologicalSorter(
            {rid: [p for p in group if p in graph] for rid, group in graph.items()}
        ).static_order()
        return list(order), sorted(stopped)
    except CycleError as exc:
        raise ConflictError("必需依赖存在环，无法生成重做顺序") from exc
