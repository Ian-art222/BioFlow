from __future__ import annotations

from pathlib import Path

import pytest

from bioflow.core.errors import ValidationFailure
from bioflow.core.graph import DependencyGraph
from bioflow.core.policy import load_policy


def test_unknown_config_section_rejected(project_root: Path) -> None:
    config = project_root / "bioflow.yaml"
    config.write_text(config.read_text(encoding="utf-8") + "\nunknown_section: 1\n", encoding="utf-8")
    with pytest.raises(ValidationFailure):
        load_policy(project_root)


def test_protected_paths_cannot_be_unprotected_by_profile(project_root: Path) -> None:
    config = project_root / "bioflow.yaml"
    text = config.read_text(encoding="utf-8").replace(
        "  protected:\n    - Database\n", "  protected: []\n"
    )
    config.write_text(text, encoding="utf-8")
    bundle = load_policy(project_root)
    assert "Database" in bundle.protected_paths()


def test_profile_merge(project_root: Path) -> None:
    config = project_root / "bioflow.yaml"
    text = config.read_text(encoding="utf-8")
    text = text.replace("  profile: null", "  profile: scRNA-seq")
    text += """
profiles:
  scRNA-seq:
    figure:
      dpi: 600
"""
    config.write_text(text, encoding="utf-8")
    bundle = load_policy(project_root)
    assert bundle.base.figure.dpi == 300
    assert bundle.for_profile("scRNA-seq").figure.dpi == 600


def test_graph_cycle_detection() -> None:
    graph = DependencyGraph([("a", "b"), ("b", "c")])
    assert graph.descendants("a") == {"b", "c"}
    assert graph.ancestors("c") == {"a", "b"}
    assert graph.closure(["c"]) == {"a", "b", "c"}
    with pytest.raises(Exception):
        graph.add_edge("c", "a")
    with pytest.raises(Exception):
        graph.add_edge("a", "a")
    assert graph.is_acyclic()


def test_graph_shared_upstream() -> None:
    graph = DependencyGraph([("qc", "harmony"), ("qc", "cca"), ("harmony", "cluster")])
    assert graph.descendants("qc") == {"harmony", "cca", "cluster"}
    assert graph.closure(["cluster", "cca"]) == {"qc", "harmony", "cca", "cluster"}
