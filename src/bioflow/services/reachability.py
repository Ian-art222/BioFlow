"""Use a bounded graph query or its full-graph reference implementation."""

import os

from ..core.graph import DependencyGraph
from ..storage.repositories import Repository


def closure(repo: Repository, seeds: set[str], *, upstream: bool) -> set[str]:
    if os.getenv("BIOFLOW_IMPACT_FAST") == "0":
        graph = DependencyGraph(repo.dependency_edges())
        if upstream:
            return graph.closure(seeds)
        return seeds.union(*(graph.descendants(rid) for rid in seeds))
    return repo.reachable(seeds, upstream=upstream)
