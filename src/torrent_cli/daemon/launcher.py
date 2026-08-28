from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import cast

from torrent_cli.config import get_daemon_log_path
from torrent_cli.daemon.settings import DaemonSettings
from torrent_cli.ipc.client import IpcClient
from torrent_cli.ipc.endpoint import read_endpoint, remove_stale_endpoint_if_dead
from torrent_cli.ipc.errors import (
    DaemonError,
    DaemonShutdownError,
    DaemonStartupError,
    DaemonUnavailableError,
    InvalidIpcResponseError,
    IpcRequestTimeoutError,
    IpcResponseLostError,
    ProtocolMismatchError,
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
        except ProtocolMismatchError:
            # A crashed daemon from a previous incompatible release can leave
            # its endpoint behind.  Recover only when the recorded process is
            # dead; a live incompatible daemon must remain an explicit error.
            if not remove_stale_endpoint_if_dead():
                raise
        except (
            DaemonUnavailableError,
            IpcRequestTimeoutError,
            IpcResponseLostError,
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
            except ProtocolMismatchError:
                if not remove_stale_endpoint_if_dead():
                    raise
            except (
                DaemonUnavailableError,
                IpcRequestTimeoutError,
                IpcResponseLostError,
            ):
                # Another concurrent CLI may have won the singleton lock and
                # is still publishing readiness. Keep waiting for that daemon
                # even if this process's startup attempt already exited.
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        raise DaemonStartupError(f"torrent daemon failed to start; see {log_path}")

    def stop(self) -> bool:
        """Stop the daemon, retaining the historical boolean API."""

        stopped, _ = self.stop_result()
        return stopped

    def stop_result(self) -> tuple[bool, list[str]]:
        """Stop the daemon and return job IDs captured at shutdown admission."""

        deadline = time.monotonic() + self.shutdown_timeout
        active_job_ids: list[str] = []
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise IpcRequestTimeoutError("daemon shutdown timed out")
            result = self.client.request("system.shutdown", timeout=remaining)
            raw_ids = result.get("active_job_ids", [])
            if isinstance(raw_ids, list):
                active_job_ids = [str(item) for item in raw_ids]
        except DaemonUnavailableError:
            return False, []
        except IpcRequestTimeoutError as exc:
            raise DaemonShutdownError("daemon did not acknowledge shutdown") from exc
        except IpcResponseLostError:
            # The shutdown request may have been accepted before its response
            # was lost.  Continue observing the endpoint within the bounded
            # shutdown deadline; a still-running daemon will time out cleanly.
            pass
        except ProtocolMismatchError:
            # Treat a protocol-mismatched endpoint as stopped only when its
            # recorded daemon has exited.  A live old daemon remains an
            # explicit UNSUPPORTED_PROTOCOL error.
            if remove_stale_endpoint_if_dead():
                return False, []
            raise
        except DaemonError as exc:
            if exc.code != "DAEMON_STOPPING":
                raise
        while time.monotonic() < deadline:
            try:
                remaining = deadline - time.monotonic()
                self.ping(timeout=min(remaining, 1.0))
            except DaemonUnavailableError:
                return True, active_job_ids
            except IpcRequestTimeoutError:
                pass
            except InvalidIpcResponseError:
                # The daemon may close an in-flight ping while tearing down
                # its listener after acknowledging shutdown. Keep polling
                # within the bounded shutdown deadline.
                pass
            except IpcResponseLostError:
                # The listener can close while the final ping is in flight.
                pass
            time.sleep(0.1)
        raise DaemonShutdownError("torrent daemon did not stop cleanly")

    def restart(self) -> dict[str, object]:
        self.stop_result()
        return self.start()

    def status(self) -> dict[str, object]:
        try:
            endpoint = read_endpoint()
        except ProtocolMismatchError:
            # A stale endpoint from a crashed older release is equivalent to
            # no daemon.  Never hide a live incompatible daemon, however.
            if remove_stale_endpoint_if_dead():
                return {"state": "stopped"}
            raise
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
