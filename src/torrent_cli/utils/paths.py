from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from torrent_cli.exceptions.torrent import InsufficientDiskSpaceError, OutputDirectoryError


def normalize_path(path: Path) -> Path:
    """Normalize a user path without requiring it to exist or be accessible.

    Submission admission must be able to persist an invalid/inaccessible path
    for asynchronous daemon-side validation.  ``resolve(strict=False)`` is
    preferred, with an absolute lexical fallback for broken symlink loops and
    other platform-specific resolution errors.
    """

    candidate = path.expanduser()
    try:
        return candidate.resolve(strict=False)
    except (OSError, RuntimeError):
        return Path(os.path.abspath(str(candidate)))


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
