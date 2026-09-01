from __future__ import annotations

import queue
import threading
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client
from uuid import uuid4

import pytest
from pydantic import ValidationError

from torrent_cli.daemon.settings import DaemonSettings
from torrent_cli.ipc.client import IpcClient
from torrent_cli.ipc.errors import IpcResponseLostError
from torrent_cli.ipc.protocol import build_request, decode_response, encode_request
from torrent_cli.ipc.schemas import IpcResponse, JobAddParams
from torrent_cli.ipc.server import IpcServer


def test_strict_request_and_command_parameters() -> None:
    with pytest.raises(ValidationError):
        JobAddParams.model_validate(
            {
                "submission_id": str(uuid4()),
                "source_type": "magnet",
                "source_value": "magnet:?xt=urn:btih:test",
                "output_path": "downloads",
                "unexpected": True,
            }
        )
    with pytest.raises(ValidationError):
        JobAddParams.model_validate(
            {
                "submission_id": str(uuid4()),
                "source_type": "magnet",
                "source_value": "magnet:?xt=urn:btih:test\x00",
                "output_path": "downloads",
            }
        )


def test_daemon_settings_restrict_remote_and_invalid_protocol() -> None:
    with pytest.raises(ValueError, match="127.0.0.1"):
        DaemonSettings(host="0.0.0.0")
    with pytest.raises(ValueError, match="protocol"):
        DaemonSettings(protocol_version=1)


def test_server_rejects_explicit_invalid_authentication_key() -> None:
    with pytest.raises(ValueError, match="exactly 32"):
        IpcServer(queue.Queue(), b"")


def test_authenticated_server_dispatches_and_rejects_unknown_command() -> None:
    commands: queue.Queue = queue.Queue()
    key = b"k" * 32
    server = IpcServer(commands, key, request_timeout=1.0)
    host, port = server.start()
    try:

        def respond() -> None:
            command = commands.get(timeout=2)
            command.response.put(
                IpcResponse(
                    protocol_version=2,
                    request_id=command.request.request_id,
                    ok=True,
                    result={
                        "status": "ok",
                        "state": "running",
                        "instance_id": str(uuid4()),
                        "daemon_version": "0.2.0",
                        "protocol_version": 2,
                        "pid": 1,
                        "capabilities": [
                            "background_downloads",
                            "concurrent_downloads",
                            "global_watch",
                        ],
                    },
                )
            )

        threading.Thread(target=respond, daemon=True).start()
        request = build_request("system.ping")
        connection = Client((host, port), family="AF_INET", authkey=key)
        try:
            connection.send_bytes(encode_request(request))
            response = decode_response(connection.recv_bytes(), request.request_id)
            assert response.ok
            assert response.result is not None
            assert response.result["status"] == "ok"
        finally:
            connection.close()

        unknown = build_request("job.unknown")
        connection = Client((host, port), family="AF_INET", authkey=key)
        try:
            connection.send_bytes(encode_request(unknown))
            response = decode_response(connection.recv_bytes(), unknown.request_id)
            assert not response.ok
            assert response.error is not None
            assert response.error.code == "UNKNOWN_COMMAND"
        finally:
            connection.close()
    finally:
        server.stop()


def test_idempotent_submission_retries_after_response_loss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = IpcClient()
    calls = 0
    job_id = str(uuid4())

    def request_once(request, encoded, deadline):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise IpcResponseLostError("response lost")
        return {"job_id": job_id, "status": "created", "accepted": True}

    monkeypatch.setattr(client, "_request_once", request_once)
    submission_id = str(uuid4())
    result = client.request(
        "job.add",
        {
            "submission_id": submission_id,
            "source_type": "torrent_file",
            "source_value": "fixture.torrent",
            "output_path": "downloads",
        },
    )
    assert calls == 2
    assert result["job_id"] == job_id


def test_response_loss_remains_distinct_when_endpoint_disappears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = IpcClient()
    calls = 0

    def request_once(_request, _encoded, _deadline):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise IpcResponseLostError("response lost")
        from torrent_cli.ipc.errors import DaemonUnavailableError

        raise DaemonUnavailableError("endpoint disappeared")

    monkeypatch.setattr(client, "_request_once", request_once)
    with pytest.raises(IpcResponseLostError):
        client.request("job.add", {"submission_id": str(uuid4())})


def test_authenticated_server_rejects_wrong_key() -> None:
    commands: queue.Queue = queue.Queue()
    server = IpcServer(commands, b"k" * 32, request_timeout=0.2)
    host, port = server.start()
    try:
        with pytest.raises(AuthenticationError):
            Client((host, port), family="AF_INET", authkey=b"x" * 32)
    finally:
        server.stop()


def test_authenticated_server_returns_stable_error_for_malformed_json() -> None:
    commands: queue.Queue = queue.Queue()
    server = IpcServer(commands, b"k" * 32, request_timeout=0.2)
    host, port = server.start()
    try:
        connection = Client((host, port), family="AF_INET", authkey=b"k" * 32)
        try:
            connection.send_bytes(b"not-json")
            response = IpcResponse.model_validate_json(connection.recv_bytes())
            assert not response.ok
            assert response.error is not None
            assert response.error.code == "INVALID_REQUEST"
        finally:
            connection.close()
    finally:
        server.stop()
