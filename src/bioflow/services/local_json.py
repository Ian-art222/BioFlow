"""Read bounded, schema-validated JSON files explicitly supplied to the CLI."""

import os
import stat
from pathlib import Path

from pydantic import ValidationError

from ..core.errors import SafetyError, UsageError

MAX_JSON = 16 * 1024 * 1024


def read_json(path: Path, model, *, label: str = "审核清单"):
    if path.suffix.lower() != ".json":
        raise UsageError(f"请提供 JSON 格式的{label}")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > MAX_JSON:
                raise SafetyError(f"{label}必须是 16 MiB 以内的普通文件")
            raw = handle.read(MAX_JSON + 1)
        if len(raw) > MAX_JSON:
            raise UsageError(f"{label}过大")
        return model.model_validate_json(raw).model_dump()
    except (OSError, ValidationError) as exc:
        raise UsageError(f"无法读取{label}，请核对原始 JSON 格式") from exc
