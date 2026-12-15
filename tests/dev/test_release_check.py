"""Release metadata and archive integrity, using only synthetic archives."""

import io
import tarfile
from email.message import Message

import pytest
from scripts import release_check as release

from bioflow import __version__


def test_metadata_uses_declared_requirements():
    metadata = Message()
    metadata["Name"] = "bioflow"
    metadata["Version"] = __version__
    metadata["Requires-Python"] = ">=3.11"
    with pytest.raises(ValueError, match="dependencies"):
        release.verify_metadata(metadata)


@pytest.mark.parametrize("name", ["../extra", "src/bioflow/web/app.js"])
def test_reject_partial_or_unsafe_sdist(tmp_path, name):
    archive = tmp_path / f"bioflow-{__version__}.tar.gz"
    with tarfile.open(archive, "w:gz") as stream:
        member = tarfile.TarInfo(f"bioflow-{__version__}/{name}")
        member.size = 1
        stream.addfile(member, io.BytesIO(b"x"))
    with pytest.raises(ValueError):
        release.verify_sdist(archive)


def test_candidate_docs_match_runtime():
    for name in ("README.md", "CHANGELOG.md", "docs/UPGRADE.md", "docs/RELEASE_CHECKLIST.md"):
        assert __version__ in (release.ROOT / name).read_text()
    manual = (release.ROOT / "docs/UPGRADE.md").read_text()
    for command in (
        "--no-index",
        "pip check",
        "backup --to",
        "workspace rollback",
        "workspace upgrade",
        "plan apply",
        "integrity_check",
        "foreign_key_check",
    ):
        assert command in manual


def test_public_sources_only():
    import tomllib

    build = tomllib.loads((release.ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]
    names = set(build["targets"]["sdist"]["include"])
    assert "/docs" not in names and "/tests" not in names and "/scripts" not in names
    assert all(not name.startswith(("/docs/", "/tests/")) for name in names)
    assert {"/README.md", "/LICENSE", "/src/bioflow/__init__.py"} <= names
    assert {n for n in names if n.startswith("/scripts/")} == {"/scripts/release_check.py"}


def test_reviewer_pins_implicit_hatch_metadata():
    assert ".gitignore" in release.public_files()
