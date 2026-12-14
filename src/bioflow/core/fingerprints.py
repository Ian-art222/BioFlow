"""File identity and versioning.

Default fingerprints are *metadata only* (size + mtime + inode) because full
hashing of multi-GB RDS/BAM files on every command is unacceptable. A strong
SHA-256 fingerprint can be requested explicitly and is always recomputed before
a destructive file operation.
"""

from __future__ import annotations

import hashlib
import stat as stat_mode
from pathlib import Path
from typing import Any

CHUNK = 1024 * 1024


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def file_fingerprint(path: Path, *, strong: bool = False) -> dict[str, Any]:
    stat = path.stat()
    fp: dict[str, Any] = {
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "inode": stat.st_ino,
        "device": stat.st_dev,
        "strength": "metadata",
    }
    if strong:
        fp["sha256"] = sha256_file(path)
        fp["strength"] = "sha256"
    return fp


def fingerprint_matches(
    fingerprint: dict[str, Any] | None,
    path: Path,
    *,
    strong: bool = False,
) -> bool:
    """True when the file on disk still matches the registered fingerprint."""
    if not fingerprint:
        return False
    try:
        stat = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    if not stat_mode.S_ISREG(stat.st_mode):
        return False
    if fingerprint.get("size") != stat.st_size:
        return False
    if fingerprint.get("mtime_ns") != stat.st_mtime_ns:
        return False
    if strong or fingerprint.get("sha256"):
        expected = fingerprint.get("sha256")
        if expected and sha256_file(path) != expected:
            return False
    return True


def fingerprint_differs_reason(fingerprint: dict[str, Any] | None, path: Path) -> str:
    if not path.exists():
        return "missing"
    if not fingerprint:
        return "no_fingerprint"
    stat = path.stat()
    if fingerprint.get("size") != stat.st_size:
        return "size_changed"
    if fingerprint.get("mtime_ns") != stat.st_mtime_ns:
        return "mtime_changed"
    return "unchanged"
