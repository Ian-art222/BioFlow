"""Bounded read-only lookup of explicitly located numbers in registered outputs."""

import csv
import io
import os
import re
import stat
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

from ..core.errors import BioFlowError
from ..core.fingerprints import compare_fingerprints, metadata
from ..core.paths import resolve_project_path
from .artifacts import artifact_availability

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 20000


def _read(path, fingerprint):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
            return "unsupported_source", None
        check = compare_fingerprints(fingerprint, metadata(before))
        if not check.matches or check.strength == "partial_metadata":
            return "identity_unverified", None
        raw = stream.read(MAX_BYTES + 1)
        if (
            len(raw) != before.st_size
            or metadata(os.fstat(fd)) != metadata(before)
            or metadata(path.lstat()) != metadata(before)
        ):
            return "fingerprint_changed", None
        return None, raw.decode("utf-8-sig")


def _decimal(text):
    if not re.fullmatch(
        r"[+-]?(?:[0-9]{1,40}(?:\.[0-9]{0,40})?|\.[0-9]{1,40})(?:[eE][+-]?[0-9]{1,2})?", text
    ):
        raise InvalidOperation
    return Decimal(text)


def _lookup(text, separator, spec, panel):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=separator, strict=True)
    columns = next(reader, [])
    if (
        not columns
        or len(columns) > 128
        or len(set(columns)) != len(columns)
        or "" in columns
        or "\x00" in text
    ):
        return {"status": "invalid_table"}
    names = [spec[k] for k in ("key_column", "group_column", "column", "unit_column")]
    if panel:
        names.append("panel")
    if len(names) != len(set(names)) or not set(names).issubset(columns):
        return {"status": "column_mismatch"}
    found = None
    for index, values in enumerate(reader, 1):
        if index > MAX_ROWS:
            return {"status": "row_limit"}
        if len(values) != len(columns):
            return {"status": "invalid_table"}
        row = dict(zip(columns, values, strict=True))
        if (
            row[spec["key_column"]] != spec["key"]
            or row[spec["group_column"]] != spec["group"]
            or (panel and row["panel"] != panel)
        ):
            continue
        if found is not None:
            return {"status": "duplicate_key"}
        found = row
    if found is None:
        return {"status": "key_not_found"}
    if found[spec["unit_column"]] != spec["unit"]:
        return {"status": "unit_mismatch"}
    try:
        value = _decimal(found[spec["column"]])
        expected = _decimal(spec["expected"])
        with localcontext() as ctx:
            ctx.prec = 180
            rounding = ROUND_HALF_EVEN if spec["rounding"] == "half_even" else ROUND_HALF_UP
            rounded = value.quantize(Decimal(1).scaleb(-spec["places"]), rounding=rounding)
    except InvalidOperation:
        return {"status": "invalid_number"}
    status = "match" if rounded == expected else "value_mismatch"
    if value and expected and value.is_signed() != expected.is_signed():
        status = "opposite_direction"
    return {
        "status": status,
        "value": str(value),
        "rounded": str(rounded),
        "key": spec["key"],
        "group": spec["group"],
        "column": spec["column"],
        "unit": spec["unit"],
        "panel": panel,
    }


def verify(session, link):
    locator = link["locator"]
    if not (spec := locator.get("number")):
        return {"status": "unverified"}
    artifact = session.repo.find_artifact(link["artifact_id"])
    run = session.repo.find_run(link["run_id"])
    if not artifact or not run:
        return {"status": "missing_record"}
    if (
        run["version"] != link["run_version"]
        or artifact["fingerprint"] != link["fingerprint"]
        or artifact["producing_run_id"] != run["id"]
    ):
        return {"status": "version_mismatch"}
    rel = artifact["relpath"]
    if (
        artifact["protected"]
        or session.is_protected(rel)
        or artifact["ownership"] != "owned"
        or not rel.lower().endswith((".csv", ".tsv"))
    ):
        return {"status": "unsupported_source"}
    _, reason = artifact_availability(session.root, artifact)
    if reason:
        return {"status": reason}
    try:
        path = resolve_project_path(session.root, rel)
        issue, text = _read(path, link["fingerprint"])
        if issue:
            return {"status": issue}
        sep = "," if path.suffix.lower() == ".csv" else "\t"
        return _lookup(text, sep, spec, locator.get("panel"))
    except (UnicodeError, csv.Error):
        return {"status": "invalid_table"}
    except (OSError, BioFlowError):
        return {"status": "file_unavailable"}


def check(session, version_id):
    claim = session.repo.claim(version_id)
    return {
        "version_id": version_id,
        "checks": [
            {"link_id": link["id"], "artifact_id": link["artifact_id"], **verify(session, link)}
            for link in claim["links"]
        ],
    }
