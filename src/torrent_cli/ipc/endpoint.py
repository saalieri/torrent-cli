from __future__ import annotations

import os
import tempfile
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from torrent_cli import __version__
from torrent_cli.config import get_endpoint_path
from torrent_cli.ipc.schemas import IPC_PROTOCOL_VERSION


class EndpointMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    pid: int = Field(gt=0)
    instance_id: UUID
    host: str = "127.0.0.1"
    port: int = Field(gt=0, le=65535)
    protocol_version: int = IPC_PROTOCOL_VERSION
    app_version: str = __version__
    started_at: int = Field(gt=0)

    @field_validator("instance_id")
    @classmethod
    def instance_id_must_be_v4(cls, value: UUID) -> UUID:
        if value.version != 4:
            raise ValueError("daemon instance_id must be a UUIDv4")
        return value

    @field_validator("host")
    @classmethod
    def require_loopback(cls, value: str) -> str:
        if value != "127.0.0.1":
            raise ValueError("daemon endpoint must use 127.0.0.1")
        return value

    @field_validator("protocol_version")
    @classmethod
    def require_supported_protocol(cls, value: int) -> int:
        if value != IPC_PROTOCOL_VERSION:
            raise ValueError("unsupported daemon protocol version")
        return value


def write_endpoint(metadata: EndpointMetadata, path: Path | None = None) -> None:
    destination = path or get_endpoint_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = metadata.model_dump_json(indent=2).encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix="daemon.", suffix=".tmp", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_endpoint(path: Path | None = None) -> EndpointMetadata | None:
    destination = path or get_endpoint_path()
    try:
        raw = destination.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError("unable to read daemon runtime metadata") from exc
    if len(raw) > 16 * 1024:
        raise ValueError("daemon runtime metadata is too large")
    try:
        metadata = EndpointMetadata.model_validate_json(raw)
    except Exception as exc:
        raise ValueError("daemon runtime metadata is invalid") from exc
    return metadata


def remove_endpoint_if_owned(instance_id: UUID, path: Path | None = None) -> None:
    destination = path or get_endpoint_path()
    try:
        current = read_endpoint(destination)
    except ValueError:
        current = None
    if current is not None and current.instance_id == instance_id:
        with suppress(FileNotFoundError):
            destination.unlink()


def endpoint_now() -> int:
    return int(datetime.now(UTC).timestamp() * 1000)
