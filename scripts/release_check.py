"""Verify the local wheel against source and print a sha256sum-compatible digest."""

import hashlib
import sys
import zipfile
from email.parser import BytesParser
from pathlib import Path

from bioflow import __version__

ROOT = Path(__file__).resolve().parents[1]


def verify_wheel(path):
    expected = {"bioflow/BioFlow.LICENSE": ROOT / "LICENSE"}
    for base, prefix in (
        (ROOT / "src/bioflow", "bioflow"),
        (ROOT / "skills", "bioflow/bundled_skills"),
    ):
        for file in base.rglob("*"):
            if file.is_file() and "__pycache__" not in file.parts and file.suffix != ".pyc":
                expected[f"{prefix}/{file.relative_to(base).as_posix()}"] = file
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        info = f"bioflow-{__version__}.dist-info/"
        if len(set(names)) != len(names) or (info + "METADATA") not in names:
            raise ValueError("invalid wheel version or duplicate paths")
        metadata = BytesParser().parsebytes(archive.read(info + "METADATA"))
        if metadata["Name"] != "bioflow" or metadata["Version"] != __version__:
            raise ValueError("wheel metadata mismatch")
        if set(expected) != {name for name in names if not name.startswith(info)}:
            raise ValueError("source and wheel manifests differ")
        for name, file in expected.items():
            if archive.read(name) != file.read_bytes():
                raise ValueError(f"source mismatch: {name}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    wheel = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else ROOT / f"dist/bioflow-{__version__}-py3-none-any.whl"
    )
    print(verify_wheel(wheel), wheel.name, sep="  ")
