"""BioFlow - local-first bioinformatics project management toolkit.

The package is organised in strict layers:

    cli / mcp  ->  services  ->  core + storage

``core`` and ``storage`` never import ``typer``, ``rich`` or the MCP SDK.
"""

from __future__ import annotations

__version__ = "4.2.0"
SCHEMA_VERSION = 4

__all__ = ["__version__", "SCHEMA_VERSION"]
