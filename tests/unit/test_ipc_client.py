from __future__ import annotations

from multiprocessing import AuthenticationError
from uuid import uuid4

import pytest

from torrent_cli.ipc import client as ipc_client
from torrent_cli.ipc.endpoint import EndpointMetadata
from torrent_cli.ipc.errors import (
    DaemonError,
    DaemonUnavailableError,
    IpcAuthenticationError,
    IpcRequestTimeoutError,
)
from torrent_cli.ipc.protocol import encode_response
from torrent_cli.ipc.schemas import IpcErrorResponse, IpcResponse


def _endpoint() -> EndpointMetadata:
    return EndpointMetadata(
        pid=1,
        instance_id=uuid4(),
        port=12345,
        started_at=1,
    )


def test_client_reports_absent_endpoint_as_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ipc_client, "read_endpoint", lambda: None)
    with pytest.raises(DaemonUnavailableError):
        ipc_client.IpcClient().request("system.ping")


def test_client_maps_authentication_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ipc_client, "read_endpoint", _endpoint)

    def fail_client(*_args, **_kwargs):
        raise AuthenticationError("wrong key")

    monkeypatch.setattr(ipc_client, "Client", fail_client)
    with pytest.raises(IpcAuthenticationError):
        ipc_client.IpcClient().request("system.ping")


def test_client_maps_request_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ipc_client, "read_endpoint", _endpoint)

    class SilentConnection:
        def poll(self, _timeout: float) -> bool:
            return False

        def send_bytes(self, _payload: bytes) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr(ipc_client, "Client", lambda *_args, **_kwargs: SilentConnection())
    with pytest.raises(IpcRequestTimeoutError):
        ipc_client.IpcClient(request_timeout=0.02).request("system.ping", timeout=0.03)


def test_client_preserves_daemon_error_details(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ipc_client, "read_endpoint", _endpoint)

    class ErrorConnection:
        def __init__(self) -> None:
            self.payload = b""

        def send_bytes(self, payload: bytes) -> None:
            self.payload = payload

        def poll(self, _timeout: float) -> bool:
            return True

        def recv_bytes(self, _maximum: int) -> bytes:
            from torrent_cli.ipc.protocol import decode_request

            request = decode_request(self.payload)
            return encode_response(
                IpcResponse(
                    protocol_version=2,
                    request_id=request.request_id,
                    ok=False,
                    error=IpcErrorResponse(
                        code="ACTIVE_DOWNLOAD_LIMIT_REACHED",
                        message="full",
                        retryable=True,
                        details={"active": 3, "maximum": 3},
                    ),
                )
            )

        def close(self) -> None:
            pass

    monkeypatch.setattr(ipc_client, "Client", lambda *_args, **_kwargs: ErrorConnection())
    with pytest.raises(DaemonError) as caught:
        ipc_client.IpcClient().request("system.status")
    assert caught.value.code == "ACTIVE_DOWNLOAD_LIMIT_REACHED"
    assert caught.value.details == {"active": 3, "maximum": 3}
