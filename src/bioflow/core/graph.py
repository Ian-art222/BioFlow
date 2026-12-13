"""Dependency graph over run IDs.

SQLite stays the source of truth; NetworkX is only used for in-memory
reachability queries (ancestors/descendants/closure) and cycle detection.
Edges always point parent -> child and mean "required dependency".
"""

from __future__ import annotations

from collections.abc import Iterable

import networkx as nx

from .errors import ConflictError


class DependencyGraph:
    def __init__(self, edges: Iterable[tuple[str, str]] = ()) -> None:
        self.g = nx.DiGraph()
        for parent, child in edges:
            self.g.add_edge(parent, child)

    # ------------------------------------------------------------------ #
    def has_node(self, node: str) -> bool:
        return node in self.g

    def add_edge(self, parent: str, child: str, *, allow_missing: bool = False) -> None:
        if parent == child:
            raise ConflictError(
                "节点不能依赖自身",
                details={"run_id": parent},
            )
        if not allow_missing:
            for node in (parent, child):
                if node not in self.g:
                    self.g.add_node(node)
        if self.would_cycle(parent, child):
            raise ConflictError(
                "依赖关系会形成循环",
                details={"parent": parent, "child": child},
                recovery_hint="请检查输入版本，依赖必须构成有向无环图",
            )
        self.g.add_edge(parent, child)

    def would_cycle(self, parent: str, child: str) -> bool:
        """Adding parent->child creates a cycle iff parent is reachable from child."""
        if parent == child:
            return True
        if parent not in self.g or child not in self.g:
            return False
        return nx.has_path(self.g, child, parent)

    # ------------------------------------------------------------------ #
    def descendants(self, node: str) -> set[str]:
        if node not in self.g:
            return set()
        return set(nx.descendants(self.g, node))

    def ancestors(self, node: str) -> set[str]:
        if node not in self.g:
            return set()
        return set(nx.ancestors(self.g, node))

    def closure(self, tips: Iterable[str]) -> set[str]:
        result: set[str] = set()
        for tip in tips:
            result.add(tip)
            result |= self.ancestors(tip)
        return result

    def subgraph_for(self, runs: Iterable[str]) -> nx.DiGraph:
        nodes = set(runs)
        return self.g.subgraph(nodes).copy()

    def edges(self) -> list[tuple[str, str]]:
        return list(self.g.edges())

    def is_acyclic(self) -> bool:
        return nx.is_directed_acyclic_graph(self.g)

    def topological(self, runs: Iterable[str]) -> list[str]:
        sub = self.g.subgraph(set(runs))
        return list(nx.topological_sort(sub))
