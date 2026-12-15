"""Verify local wheel and source archives against source and print a sha256sum-compatible digest."""

import configparser
import hashlib
import sys
import tarfile
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path

from packaging.requirements import Requirement

from bioflow import __version__

ROOT = Path(__file__).resolve().parents[1]


PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]


def verify_metadata(metadata):
    if metadata["Name"] != PROJECT["name"] or metadata["Version"] != __version__:
        raise ValueError("package metadata mismatch")
    extras = PROJECT["optional-dependencies"]
    expected = [Requirement(value) for value in PROJECT["dependencies"]]
    for group, values in extras.items():
        expected.extend(Requirement(f"{value}; extra == '{group}'") for value in values)
    actual = [Requirement(value) for value in metadata.get_all("Requires-Dist", [])]
    if (
        metadata["Requires-Python"] != PROJECT["requires-python"]
        or set(metadata.get_all("Provides-Extra", [])) != set(extras)
        or len(actual) != len(expected)
        or set(actual) != set(expected)
    ):
        raise ValueError("declared dependencies differ")


def public_files():
    build = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]
    # Hatchling also ships the repository ignore rules as sdist metadata.
    if hashlib.sha256((ROOT / ".gitignore").read_bytes()).hexdigest() != "40a5be03d3cc22dcf6a8f797e81833a467201b66e046f15456a6dac2bf0a180c":
        raise ValueError("unreviewed ignore rules")
    names = {"pyproject.toml", ".gitignore"}
    for item in build["targets"]["sdist"]["include"]:
        name = item.removeprefix("/")
        if name not in {"README.md", "LICENSE", "scripts/release_check.py"} and (
            not name.startswith(("src/bioflow/", "skills/"))
            or Path(name).suffix not in {".md", ".py", ".css", ".js", ".html", ".sql", ".yaml", ".json", ".txt", ".toml", ".sh", ".yml"}
        ):
            raise ValueError("private resource")
        path = ROOT / name
        if (name in names or ".." in Path(name).parts or not path.is_file()
                or path.resolve() != path.absolute() or zipfile.is_zipfile(path)
                or tarfile.is_tarfile(path)):
            raise ValueError("unexpected public source")
        names.add(name)
    return names


def verify_sdist(path):
    """Compare every regular file to the repository without extracting the archive."""
    prefix = f"bioflow-{__version__}/"
    expected = {prefix + name: ROOT / name for name in public_files()}
    info = prefix + "PKG-INFO"
    seen = set()
    with tarfile.open(path, "r:gz") as archive:
        for item in archive:
            name = item.name
            if not item.isfile() or name in seen or (name != info and name not in expected):
                raise ValueError(f"unexpected sdist entry: {name}")
            seen.add(name)
            if name == info:
                verify_metadata(BytesParser().parsebytes(archive.extractfile(item).read()))
            else:
                source = expected[name]
                if (
                    source.is_symlink()
                    or item.size != source.stat().st_size
                    or (archive.extractfile(item).read() != source.read_bytes())
                ):
                    raise ValueError(f"source mismatch: {name}")
    if seen != set(expected) | {info}:
        raise ValueError("incomplete sdist")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_wheel(path):
    expected = {"bioflow/BioFlow.LICENSE": ROOT / "LICENSE"}
    for name in public_files():
        if name.startswith("src/"):
            expected[name[4:]] = ROOT / name
        if name.startswith("skills/"):
            expected["bioflow/bundled_skills/" + name[7:]] = ROOT / name
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        info = f"bioflow-{__version__}.dist-info/"
        if len(set(names)) != len(names) or (info + "METADATA") not in names:
            raise ValueError("invalid wheel version or duplicate paths")
        if {name for name in names if name.startswith(info)} != {
            info + suffix for suffix in ("METADATA", "WHEEL", "licenses/LICENSE", "RECORD", "entry_points.txt")
        }:
            raise ValueError("unexpected metadata member")
        metadata = BytesParser().parsebytes(archive.read(info + "METADATA"))
        verify_metadata(metadata)
        cli = configparser.ConfigParser()
        cli.read_string(archive.read(info + "entry_points.txt").decode())
        if dict(cli["console_scripts"]) != PROJECT["scripts"]:
            raise ValueError("CLI entry point mismatch")
        if archive.read(info + "licenses/LICENSE") != (ROOT / "LICENSE").read_bytes():
            raise ValueError("license mismatch")
        if set(expected) != {name for name in names if not name.startswith(info)}:
            raise ValueError("source and wheel manifests differ")
        for name, file in expected.items():
            if archive.read(name) != file.read_bytes():
                raise ValueError(f"source mismatch: {name}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    for path in map(Path, sys.argv[1:] or [ROOT / f"dist/bioflow-{__version__}-py3-none-any.whl"]):
        check = verify_sdist if path.name.endswith(".tar.gz") else verify_wheel
        print(check(path), path.name, sep="  ")
