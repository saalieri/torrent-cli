from __future__ import annotations

import json
from uuid import UUID, uuid4

from pydantic import ValidationError

from torrent_cli import __version__
from torrent_cli.ipc.errors import InvalidIpcResponseError, ProtocolMismatchError
from torrent_cli.ipc.schemas import (
    IPC_PROTOCOL_VERSION,
    MAX_IPC_MESSAGE_BYTES,
    IpcRequest,
    IpcResponse,
)


def build_request(
    command: str,
    params: dict[str, object] | None = None,
    *,
    protocol_version: int = IPC_PROTOCOL_VERSION,
) -> IpcRequest:
    return IpcRequest(
        protocol_version=protocol_version,
        request_id=uuid4(),
        command=command,
        params=params or {},
        client_version=__version__,
    )


def encode_request(request: IpcRequest, *, max_bytes: int = MAX_IPC_MESSAGE_BYTES) -> bytes:
    payload = request.model_dump_json().encode("utf-8")
    if len(payload) > max_bytes:
        raise InvalidIpcResponseError("IPC request exceeds the 1 MiB limit")
    return payload


def decode_request(
    payload: bytes,
    *,
    max_bytes: int = MAX_IPC_MESSAGE_BYTES,
    protocol_version: int = IPC_PROTOCOL_VERSION,
) -> IpcRequest:
    if len(payload) > max_bytes:
        raise InvalidIpcResponseError("IPC request exceeds the 1 MiB limit")
    try:
        request = IpcRequest.model_validate_json(payload)
    except (ValidationError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidIpcResponseError("invalid IPC request") from exc
    if request.protocol_version != protocol_version:
        raise ProtocolMismatchError("unsupported IPC protocol version")
    return request


def encode_response(response: IpcResponse, *, max_bytes: int = MAX_IPC_MESSAGE_BYTES) -> bytes:
    payload = response.model_dump_json().encode("utf-8")
    if len(payload) > max_bytes:
        raise InvalidIpcResponseError("IPC response exceeds the 1 MiB limit")
    return payload


def decode_response(
    payload: bytes,
    request_id: UUID,
    *,
    max_bytes: int = MAX_IPC_MESSAGE_BYTES,
    protocol_version: int = IPC_PROTOCOL_VERSION,
) -> IpcResponse:
    if len(payload) > max_bytes:
        raise InvalidIpcResponseError("IPC response exceeds the 1 MiB limit")
    try:
        response = IpcResponse.model_validate_json(payload)
    except (ValidationError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidIpcResponseError("invalid IPC response") from exc
    if response.protocol_version != protocol_version:
        raise ProtocolMismatchError("unsupported IPC protocol version")
    if response.request_id != request_id:
        raise InvalidIpcResponseError("IPC response request ID does not match")
    return response
