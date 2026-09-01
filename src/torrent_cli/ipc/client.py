from __future__ import annotations

import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client
from typing import Any

from pydantic import ValidationError

from torrent_cli.ipc.auth import load_or_create_key
from torrent_cli.ipc.endpoint import read_endpoint, remove_stale_endpoint_if_dead
from torrent_cli.ipc.errors import (
    DaemonError,
    DaemonUnavailableError,
    InvalidIpcResponseError,
    IpcAuthenticationError,
    IpcRequestTimeoutError,
    IpcResponseLostError,
    ProtocolMismatchError,
)
from torrent_cli.ipc.protocol import (
    build_request,
    decode_response,
    encode_request,
)
from torrent_cli.ipc.schemas import (
    IPC_PROTOCOL_VERSION,
    MAX_IPC_MESSAGE_BYTES,
    IpcRequest,
    validate_command_result,
)

_RETRY_DELAYS = (0.1, 0.25, 0.5)
_SAFE_RETRY_COMMANDS = frozenset(
    {
        "system.ping",
        "system.status",
        "system.shutdown",
        "job.add",
        "job.list",
        "job.get",
        "dashboard.snapshot",
        "metadata.inspect.get",
        "metadata.inspect.cancel",
    }
)


@contextmanager
def _socket_timeout(seconds: float) -> Iterator[None]:
    previous = socket.getdefaulttimeout()
    socket.setdefaulttimeout(seconds)
    try:
        yield
    finally:
        socket.setdefaulttimeout(previous)


class IpcClient:
    def __init__(
        self,
        *,
        connect_timeout: float = 3.0,
        request_timeout: float = 5.0,
        protocol_version: int = IPC_PROTOCOL_VERSION,
        max_message_bytes: int = MAX_IPC_MESSAGE_BYTES,
        authkey: bytes | None = None,
    ) -> None:
        if connect_timeout <= 0 or request_timeout <= 0:
            raise ValueError("IPC timeouts must be positive")
        if protocol_version != IPC_PROTOCOL_VERSION:
            raise ValueError("unsupported IPC protocol version")
        if max_message_bytes <= 0 or max_message_bytes > MAX_IPC_MESSAGE_BYTES:
            raise ValueError("IPC message size is outside the supported range")
        self.connect_timeout = connect_timeout
        self.request_timeout = request_timeout
        self.protocol_version = protocol_version
        self.max_message_bytes = max_message_bytes
        self.authkey = authkey

    def request(
        self,
        command: str,
        params: dict[str, object] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        try:
            request = build_request(command, params, protocol_version=self.protocol_version)
            encoded = encode_request(request, max_bytes=self.max_message_bytes)
        except (ValidationError, InvalidIpcResponseError) as exc:
            raise InvalidIpcResponseError("invalid IPC request") from exc
        deadline = time.monotonic() + (timeout if timeout is not None else self.request_timeout)
        attempts = len(_RETRY_DELAYS) + 1 if command in _SAFE_RETRY_COMMANDS else 1
        response_was_lost = False
        for attempt in range(attempts):
            try:
                return self._request_once(request, encoded, deadline)
            except IpcResponseLostError:
                response_was_lost = True
                if attempt >= attempts - 1:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise IpcResponseLostError("authenticated daemon response was lost") from None
                time.sleep(min(_RETRY_DELAYS[attempt], remaining))
            except DaemonUnavailableError as exc:
                # Once an authenticated connection has accepted a request,
                # a later endpoint disappearance is still a response-loss
                # transport failure.  Do not misclassify it as an offline
                # daemon (which would incorrectly enable SQLite fallback).
                if response_was_lost:
                    raise IpcResponseLostError("authenticated daemon response was lost") from exc
                if attempt >= attempts - 1:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise IpcRequestTimeoutError("IPC request timed out") from None
                time.sleep(min(_RETRY_DELAYS[attempt], remaining))
            except IpcRequestTimeoutError:
                if attempt >= attempts - 1:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise IpcRequestTimeoutError("IPC request timed out") from None
                time.sleep(min(_RETRY_DELAYS[attempt], remaining))
            except DaemonError as exc:
                if not (exc.retryable and exc.code == "REQUEST_TIMEOUT"):
                    raise
                if attempt >= attempts - 1:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise IpcRequestTimeoutError("IPC request timed out") from None
                time.sleep(min(_RETRY_DELAYS[attempt], remaining))
        raise IpcRequestTimeoutError("IPC request timed out")

    def _request_once(self, request: IpcRequest, encoded: bytes, deadline: float) -> dict[str, Any]:
        try:
            endpoint = read_endpoint()
        except ProtocolMismatchError:
            # A previous daemon can crash while leaving an endpoint that
            # advertises an older protocol. If its recorded process is gone,
            # treat that endpoint as offline so read-only commands can use
            # persisted state and submissions can auto-start. A live
            # incompatible daemon remains an explicit protocol error.
            if remove_stale_endpoint_if_dead():
                raise DaemonUnavailableError("torrent daemon is not running") from None
            raise
        except ValueError as exc:
            raise InvalidIpcResponseError("daemon runtime metadata is invalid") from exc
        if endpoint is None:
            raise DaemonUnavailableError("torrent daemon is not running")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise IpcRequestTimeoutError("IPC request timed out")
        try:
            with _socket_timeout(min(self.connect_timeout, remaining)):
                connection = Client(
                    (endpoint.host, endpoint.port),
                    family="AF_INET",
                    authkey=(self.authkey if self.authkey is not None else load_or_create_key()),
                )
        except AuthenticationError as exc:
            raise IpcAuthenticationError("daemon authentication failed") from exc
        except (OSError, EOFError) as exc:
            raise DaemonUnavailableError("unable to connect to torrent daemon") from exc
        except Exception as exc:
            raise IpcAuthenticationError("daemon authentication failed") from exc
        try:
            try:
                connection.send_bytes(encoded)
            except (OSError, EOFError) as exc:
                raise IpcResponseLostError("authenticated daemon response was lost") from exc
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise IpcRequestTimeoutError("daemon request timed out")
            try:
                ready = connection.poll(min(self.request_timeout, remaining))
            except (OSError, EOFError) as exc:
                raise IpcResponseLostError("authenticated daemon response was lost") from exc
            if not ready:
                raise IpcRequestTimeoutError("daemon request timed out")
            try:
                raw_response = connection.recv_bytes(self.max_message_bytes)
            except EOFError as exc:
                # Authentication and transport setup succeeded; losing the
                # response is an IPC/protocol failure, not an offline read.
                raise IpcResponseLostError("authenticated daemon response was lost") from exc
            except OSError as exc:
                # ``recv_bytes(maxlength=...)`` reports an oversized frame as
                # OSError.  It is a malformed response, not a retryable loss.
                raise InvalidIpcResponseError("invalid IPC response") from exc
            response = decode_response(
                raw_response,
                request.request_id,
                max_bytes=self.max_message_bytes,
                protocol_version=self.protocol_version,
            )
        except DaemonError:
            raise
        finally:
            connection.close()
        if not response.ok:
            assert response.error is not None
            error = DaemonError(
                response.error.code, response.error.message, response.error.retryable
            )
            error.details = response.error.details
            raise error
        try:
            return validate_command_result(request.command, response.result or {})
        except Exception as exc:
            raise InvalidIpcResponseError("invalid IPC response result") from exc
