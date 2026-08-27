from __future__ import annotations

import os
import secrets
from pathlib import Path

from torrent_cli.config import get_ipc_key_path


def load_or_create_key(path: Path | None = None) -> bytes:
    destination = path or get_ipc_key_path()
    destination.parent.mkdir(parents=True, exist_ok=True)

    def read_key() -> bytes:
        value = destination.read_bytes()
        if len(value) != 32:
            raise RuntimeError("IPC authentication key must be exactly 32 bytes")
        if os.name != "nt":
            try:
                os.chmod(destination, 0o600)
            except OSError as exc:
                raise RuntimeError("unable to secure IPC authentication key") from exc
        return value

    try:
        return read_key()
    except FileNotFoundError:
        key = secrets.token_bytes(32)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        mode = 0o600 if os.name != "nt" else 0o600
        try:
            fd = os.open(destination, flags, mode)
        except FileExistsError:
            return read_key()
        with os.fdopen(fd, "wb") as stream:
            stream.write(key)
            stream.flush()
            os.fsync(stream.fileno())
        return read_key()
    except OSError as exc:
        raise RuntimeError("unable to load IPC authentication key") from exc
