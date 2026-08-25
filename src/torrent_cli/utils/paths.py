from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from torrent_cli.exceptions.torrent import InsufficientDiskSpaceError, OutputDirectoryError


def resolve_output_directory(path: Path) -> Path:
    candidate = path.expanduser()
    try:
        if candidate.exists() and not candidate.is_dir():
            raise OutputDirectoryError(f"output path is not a directory: {candidate}")
        candidate.mkdir(parents=True, exist_ok=True)
        resolved = candidate.resolve()
        if not resolved.is_dir():
            raise OutputDirectoryError(f"output path is not a directory: {resolved}")
    except OSError as exc:
        raise OutputDirectoryError(
            f"unable to create output directory: {candidate}: {exc}"
        ) from exc
    try:
        with tempfile.NamedTemporaryFile(
            prefix=".torrent-cli-write-test-", dir=resolved, delete=True
        ):
            pass
    except OSError as exc:
        raise OutputDirectoryError(f"output directory is not writable: {resolved}: {exc}") from exc
    return resolved


def ensure_disk_space(directory: Path, required_bytes: int) -> None:
    try:
        usage = shutil.disk_usage(directory)
        available = usage.free if hasattr(usage, "free") else usage[2]
    except OSError as exc:
        raise OutputDirectoryError(f"unable to inspect disk space for {directory}: {exc}") from exc
    if available < required_bytes:
        raise InsufficientDiskSpaceError(required_bytes, available)
