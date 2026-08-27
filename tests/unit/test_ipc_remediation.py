from __future__ import annotations

import queue
import threading
from multiprocessing.connection import Client
from uuid import uuid4

import pytest
from pydantic import ValidationError

from torrent_cli.daemon.settings import DaemonSettings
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
        DaemonSettings(protocol_version=2)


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
                    protocol_version=1,
                    request_id=command.request.request_id,
                    ok=True,
                    result={
                        "status": "ok",
                        "state": "running",
                        "instance_id": str(uuid4()),
                        "daemon_version": "0.2.0",
                        "protocol_version": 1,
                        "pid": 1,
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
