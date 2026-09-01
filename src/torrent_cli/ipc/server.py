from __future__ import annotations

import logging
import queue
import socket
import threading
import time
from contextlib import suppress
from dataclasses import dataclass
from multiprocessing.connection import Connection, Listener
from uuid import UUID, uuid4

from pydantic import ValidationError

from torrent_cli.engine.alerts import redact_sensitive
from torrent_cli.ipc.auth import load_or_create_key
from torrent_cli.ipc.errors import ProtocolMismatchError
from torrent_cli.ipc.protocol import decode_request, encode_response
from torrent_cli.ipc.schemas import (
    COMMAND_PARAM_MODELS,
    IPC_PROTOCOL_VERSION,
    MAX_IPC_MESSAGE_BYTES,
    IpcErrorResponse,
    IpcRequest,
    IpcResponse,
    validate_command_result,
)

logger = logging.getLogger("torrent_cli.daemon")


@dataclass
class DaemonCommand:
    request: IpcRequest
    response: queue.Queue[IpcResponse]


class IpcServer:
    def __init__(
        self,
        commands: queue.Queue[DaemonCommand],
        key: bytes | None = None,
        *,
        host: str = "127.0.0.1",
        protocol_version: int = IPC_PROTOCOL_VERSION,
        max_message_bytes: int = MAX_IPC_MESSAGE_BYTES,
        request_timeout: float = 5.0,
    ) -> None:
        self.commands = commands
        # An explicitly supplied key (including an invalid empty value) must
        # be validated rather than silently replaced with the on-disk key.
        # This keeps authentication failures deterministic for tests and
        # callers constructing an isolated listener.
        self.key = key if key is not None else load_or_create_key()
        if len(self.key) != 32:
            raise ValueError("IPC authentication key must be exactly 32 bytes")
        if host != "127.0.0.1":
            raise ValueError("IPC host must be 127.0.0.1")
        if protocol_version != IPC_PROTOCOL_VERSION:
            raise ValueError("unsupported IPC protocol version")
        if max_message_bytes <= 0 or max_message_bytes > MAX_IPC_MESSAGE_BYTES:
            raise ValueError("IPC message size is outside the supported range")
        if request_timeout <= 0:
            raise ValueError("IPC limits and timeout must be positive")
        self.listener: Listener | None = None
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.host = host
        self.port = 0
        self.protocol_version = protocol_version
        self.max_message_bytes = max_message_bytes
        self.request_timeout = request_timeout

    def start(self) -> tuple[str, int]:
        self.listener = Listener((self.host, 0), family="AF_INET", backlog=16, authkey=self.key)
        address = self.listener.address
        self.port = int(address[1])
        self.thread = threading.Thread(target=self._serve, name="torrent-ipc", daemon=True)
        self.thread.start()
        return self.host, self.port

    def stop(self) -> None:
        self.stop_event.set()
        listener = self.listener
        if listener is not None:
            with suppress(OSError):
                wake = socket.create_connection((self.host, self.port), timeout=0.2)
                wake.close()
            with suppress(OSError):
                listener.close()
        if self.thread is not None:
            self.thread.join(timeout=0.5)

    def _serve(self) -> None:
        assert self.listener is not None
        while not self.stop_event.is_set():
            try:
                connection = self.listener.accept()
            except (OSError, EOFError):
                if self.stop_event.is_set():
                    break
                continue
            except Exception:
                # Authentication failures are expected from stray local
                # clients; keep the diagnostic in the daemon log only.
                logger.debug("rejected IPC connection", exc_info=True)
                continue
            try:
                self._handle(connection)
            except Exception:
                logger.exception("IPC connection handling failed")
            finally:
                connection.close()

    def _handle(self, connection: Connection) -> None:
        deadline = time.monotonic() + self.request_timeout
        try:
            # Do not let an authenticated client that never sends a frame pin
            # the sole listener thread forever.
            remaining = max(0.0, deadline - time.monotonic())
            if not connection.poll(remaining):
                return
            payload = connection.recv_bytes(self.max_message_bytes)
            request = decode_request(
                payload,
                max_bytes=self.max_message_bytes,
                protocol_version=self.protocol_version,
            )
        except Exception as exc:
            code = (
                "UNSUPPORTED_PROTOCOL"
                if isinstance(exc, ProtocolMismatchError)
                else "INVALID_REQUEST"
            )
            response = IpcResponse(
                protocol_version=self.protocol_version,
                request_id=uuid4(),
                ok=False,
                error=IpcErrorResponse(
                    code=code,
                    message=redact_sensitive(str(exc))[:1000],
                ),
            )
            self._send_response(connection, response)
            return
        model = COMMAND_PARAM_MODELS.get(request.command)
        if model is None:
            self._send_error(
                connection, request.request_id, "UNKNOWN_COMMAND", "unknown IPC command"
            )
            return
        try:
            model.model_validate(request.params)
        except ValidationError as exc:
            self._send_error(
                connection,
                request.request_id,
                "INVALID_REQUEST",
                redact_sensitive(str(exc)),
            )
            return
        logger.info("IPC command=%s request_id=%s", request.command, str(request.request_id)[:8])
        response_queue: queue.Queue[IpcResponse] = queue.Queue(maxsize=1)
        self.commands.put(DaemonCommand(request, response_queue))
        try:
            remaining = max(0.0, deadline - time.monotonic())
            response = response_queue.get(timeout=remaining)
        except queue.Empty:
            response = IpcResponse(
                protocol_version=self.protocol_version,
                request_id=request.request_id,
                ok=False,
                error=IpcErrorResponse(
                    code="REQUEST_TIMEOUT", message="daemon did not process request", retryable=True
                ),
            )
        if response.ok:
            try:
                validated_result = validate_command_result(request.command, response.result or {})
                response = IpcResponse(
                    protocol_version=self.protocol_version,
                    request_id=request.request_id,
                    ok=True,
                    result=validated_result,
                )
            except Exception:
                response = IpcResponse(
                    protocol_version=self.protocol_version,
                    request_id=request.request_id,
                    ok=False,
                    error=IpcErrorResponse(
                        code="INTERNAL_ERROR", message="daemon returned an invalid response"
                    ),
                )
        self._send_response(connection, response)

    def _send_error(
        self, connection: Connection, request_id: UUID, code: str, message: str
    ) -> None:
        response = IpcResponse(
            protocol_version=self.protocol_version,
            request_id=request_id,
            ok=False,
            error=IpcErrorResponse(code=code, message=message[:1000]),
        )
        self._send_response(connection, response)

    def _send_response(self, connection: Connection, response: IpcResponse) -> None:
        """Send a bounded response, replacing an oversized result with a stable error."""

        try:
            payload = encode_response(response, max_bytes=self.max_message_bytes)
        except Exception:
            fallback = IpcResponse(
                protocol_version=self.protocol_version,
                request_id=response.request_id,
                ok=False,
                error=IpcErrorResponse(
                    code="RESPONSE_TOO_LARGE",
                    message="IPC response exceeds the configured size limit",
                ),
            )
            payload = encode_response(fallback, max_bytes=self.max_message_bytes)
        with suppress(OSError):
            connection.send_bytes(payload)
