"""Check every Python module for reverse dependencies and direct adapter storage access."""

import ast
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src/bioflow"


def test_import_direction():
    violations = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        layer = rel.parts[0]
        forbidden = set()
        if layer in {"storage", "core", "services", "runtime.py"}:
            forbidden.update({"typer", "rich", "mcp", "bioflow.cli", "bioflow.mcp", "bioflow.web"})
        if layer in {"storage", "core", "runtime.py"}:
            forbidden.add("bioflow.services")
        if layer in {"storage", "core"}:
            forbidden.add("bioflow.runtime")
        if layer == "core":
            forbidden.add("bioflow.storage")
        if layer in {"cli", "mcp", "web"}:
            forbidden.add("bioflow.storage")
        package = ".".join(("bioflow", *rel.parent.parts))
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package)
                imports = [base + "." + item.name for item in node.names]
            elif isinstance(node, ast.Import):
                imports = [item.name for item in node.names]
            elif (
                isinstance(node, ast.Attribute)
                and layer in {"cli", "mcp", "web"}
                and node.attr in {"repo", "db"}
            ):
                violations.append((str(rel), node.lineno, node.attr))
                continue
            else:
                continue
            for name in imports:
                if any(name == mod or name.startswith(mod + ".") for mod in forbidden):
                    violations.append((str(rel), node.lineno, name))
    assert not violations, violations
