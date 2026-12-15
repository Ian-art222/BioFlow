"""File identity and versioning.

Default fingerprints are *metadata only* (size + mtime + device + inode) because full
hashing of multi-GB RDS/BAM files on every command is unacceptable. A strong
SHA-256 fingerprint can be requested explicitly. Metadata does not prove content equality.
"""

from __future__ import annotations

import hashlib
import os
import stat as stat_mode
from dataclasses import dataclass
from os import stat_result
from pathlib import Path
from typing import Any

CHUNK = 1024 * 1024


def _identity(info: stat_result):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def sha256_file(path: Path, *, expected: stat_result | None = None) -> str:
    """Read no more than the checked size, even if the file grows during hashing."""
    info = expected or path.lstat()
    digest = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb", buffering=0) as handle:
        opened = os.fstat(fd)
        if not stat_mode.S_ISREG(opened.st_mode) or _identity(info) != _identity(opened):
            raise OSError("文件身份在打开期间变化")
        remaining = info.st_size
        while remaining:
            chunk = handle.read(min(remaining, CHUNK))
            if not chunk:
                raise OSError("文件在读取期间缩短")
            digest.update(chunk)
            remaining -= len(chunk)
    return digest.hexdigest()


def _stable_digest(path: Path, info: stat_result) -> str:
    value = sha256_file(path, expected=info)
    if _identity(path.lstat()) != _identity(info):
        raise OSError("文件在核验期间变化")
    return value


def file_fingerprint(
    path: Path, *, strong: bool = False, max_bytes: int | None = None
) -> dict[str, Any]:
    info = path.lstat()
    fp = metadata(info)
    if strong and (max_bytes is None or info.st_size <= max_bytes):
        fp["sha256"] = _stable_digest(path, info)
        fp["strength"] = "sha256"
    return fp


def metadata(stat: stat_result) -> dict[str, Any]:
    return {
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "inode": stat.st_ino,
        "device": stat.st_dev,
        "strength": "metadata",
    }


@dataclass(frozen=True)
class FingerprintCheck:
    matches: bool
    reason: str
    strength: str


def compare_fingerprints(
    registered: dict[str, Any] | None, observed: dict[str, Any]
) -> FingerprintCheck:
    """Compare identity, without inferring a content change from a different inode."""
    if not registered:
        return FingerprintCheck(False, "no_fingerprint", "none")
    for key in ("size", "mtime_ns", "device", "inode"):
        expected = registered.get(key)
        if expected is None:
            if key in ("size", "mtime_ns"):
                return FingerprintCheck(False, "incomplete_fingerprint", "none")
            continue
        if observed.get(key) is None:
            return FingerprintCheck(False, "incomplete_observation", "none")
        if expected != observed[key]:
            return FingerprintCheck(False, key.removesuffix("_ns") + "_changed", "metadata")
    if registered.get("sha256") and observed.get("sha256"):
        if registered["sha256"] != observed["sha256"]:
            return FingerprintCheck(False, "sha256_changed", "sha256")
        return FingerprintCheck(True, "unchanged", "sha256")
    partial = any(registered.get(k) is None for k in ("device", "inode"))
    return FingerprintCheck(True, "unchanged", "partial_metadata" if partial else "metadata")


def check_file(
    fingerprint: dict[str, Any] | None, path: Path, *, verify_digest: bool = True
) -> FingerprintCheck:
    try:
        info = path.lstat()
        if not stat_mode.S_ISREG(info.st_mode):
            return FingerprintCheck(False, "not_regular", "none")
        observed = metadata(info)
        result = compare_fingerprints(fingerprint, observed)
        if result.matches and verify_digest and fingerprint and fingerprint.get("sha256"):
            observed["sha256"] = _stable_digest(path, info)
            return compare_fingerprints(fingerprint, observed)
        return result
    except (FileNotFoundError, NotADirectoryError):
        return FingerprintCheck(False, "missing", "none")
    except OSError:
        return FingerprintCheck(False, "file_unavailable", "none")


def fingerprint_matches(
    fingerprint: dict[str, Any] | None,
    path: Path,
    *,
    strong: bool = False,
) -> bool:
    if strong and not (fingerprint and fingerprint.get("sha256")):
        return False
    return check_file(fingerprint, path).matches


def fingerprint_differs_reason(fingerprint: dict[str, Any] | None, path: Path) -> str:
    return check_file(fingerprint, path).reason
