from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import cast

from torrent_cli.config import get_daemon_log_path
from torrent_cli.daemon.settings import DaemonSettings
from torrent_cli.ipc.client import IpcClient
from torrent_cli.ipc.endpoint import read_endpoint
from torrent_cli.ipc.errors import (
    DaemonError,
    DaemonShutdownError,
    DaemonStartupError,
    DaemonUnavailableError,
    InvalidIpcResponseError,
    IpcRequestTimeoutError,
)


class DaemonLauncher:
    def __init__(
        self,
        *,
        settings: DaemonSettings | None = None,
        startup_timeout: float | None = None,
        shutdown_timeout: float | None = None,
    ) -> None:
        config = settings or DaemonSettings()
        self.startup_timeout = (
            startup_timeout if startup_timeout is not None else config.startup_timeout_seconds
        )
        self.shutdown_timeout = (
            shutdown_timeout if shutdown_timeout is not None else config.shutdown_timeout_seconds
        )
        self.client = IpcClient(
            connect_timeout=config.connect_timeout_seconds,
            request_timeout=config.request_timeout_seconds,
            protocol_version=config.protocol_version,
            max_message_bytes=config.max_message_bytes,
        )

    def ping(self, *, timeout: float | None = None) -> dict[str, object]:
        return cast(dict[str, object], self.client.request("system.ping", timeout=timeout))

    def start(self) -> dict[str, object]:
        deadline = time.monotonic() + self.startup_timeout
        try:
            result = self.ping(
                timeout=min(max(0.0, deadline - time.monotonic()), self.client.connect_timeout)
            )
            if result.get("state", "running") == "running":
                return result
        except (
            DaemonUnavailableError,
            IpcRequestTimeoutError,
        ):
            pass
        log_path = get_daemon_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            with log_path.open("ab") as stream:
                _process = subprocess.Popen(
                    [sys.executable, "-m", "torrent_cli.daemon"],
                    stdin=subprocess.DEVNULL,
                    stdout=stream,
                    stderr=stream,
                    close_fds=True,
                    creationflags=creationflags,
                )
        else:
            with log_path.open("ab") as stream:
                _process = subprocess.Popen(
                    [sys.executable, "-m", "torrent_cli.daemon"],
                    stdin=subprocess.DEVNULL,
                    stdout=stream,
                    stderr=stream,
                    close_fds=True,
                    start_new_session=True,
                )
        while time.monotonic() < deadline:
            try:
                remaining = deadline - time.monotonic()
                result = self.ping(timeout=min(remaining, 1.0))
                if result.get("state", "running") == "running":
                    return result
            except (
                DaemonUnavailableError,
                IpcRequestTimeoutError,
            ):
                # Another concurrent CLI may have won the singleton lock and
                # is still publishing readiness. Keep waiting for that daemon
                # even if this process's startup attempt already exited.
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        raise DaemonStartupError(f"torrent daemon failed to start; see {log_path}")

    def stop(self) -> bool:
        deadline = time.monotonic() + self.shutdown_timeout
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise IpcRequestTimeoutError("daemon shutdown timed out")
            self.client.request("system.shutdown", timeout=remaining)
        except DaemonUnavailableError:
            return False
        except IpcRequestTimeoutError as exc:
            raise DaemonShutdownError("daemon did not acknowledge shutdown") from exc
        except DaemonError as exc:
            if exc.code != "DAEMON_STOPPING":
                raise
        while time.monotonic() < deadline:
            try:
                remaining = deadline - time.monotonic()
                self.ping(timeout=min(remaining, 1.0))
            except DaemonUnavailableError:
                return True
            except IpcRequestTimeoutError:
                pass
            except InvalidIpcResponseError:
                # The daemon may close an in-flight ping while tearing down
                # its listener after acknowledging shutdown. Keep polling
                # within the bounded shutdown deadline.
                pass
            time.sleep(0.1)
        raise DaemonShutdownError("torrent daemon did not stop cleanly")

    def restart(self) -> dict[str, object]:
        self.stop()
        return self.start()

    def status(self) -> dict[str, object]:
        try:
            endpoint = read_endpoint()
        except ValueError as exc:
            raise InvalidIpcResponseError("daemon runtime metadata is invalid") from exc
        if endpoint is None:
            return {"state": "stopped"}
        try:
            return cast(dict[str, object], self.client.request("system.status"))
        except DaemonUnavailableError:
            return {
                "state": "unreachable",
                "pid": endpoint.pid,
                "instance_id": str(endpoint.instance_id),
            }
