"""Run the local BioFlow snapshot against the project containing this directory."""

import sys
from pathlib import Path

from bioflow.cli.main import main

if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    sys.argv.extend(["--project", str(root)])
    main()
