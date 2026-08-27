from __future__ import annotations

from dataclasses import dataclass

from torrent_cli.ipc.schemas import IPC_PROTOCOL_VERSION, MAX_IPC_MESSAGE_BYTES


@dataclass(frozen=True)
class DaemonSettings:
    host: str = "127.0.0.1"
    protocol_version: int = 1
    max_message_bytes: int = 1_048_576
    connect_timeout_seconds: float = 3.0
    request_timeout_seconds: float = 5.0
    startup_timeout_seconds: float = 10.0
    shutdown_timeout_seconds: float = 10.0
    tick_seconds: float = 0.2
    max_commands_per_tick: int = 50
    progress_snapshot_seconds: float = 3.0

    def __post_init__(self) -> None:
        if self.host != "127.0.0.1":
            raise ValueError("daemon IPC host must be 127.0.0.1")
        if self.protocol_version != IPC_PROTOCOL_VERSION:
            raise ValueError("unsupported IPC protocol version")
        if self.max_message_bytes <= 0 or self.max_message_bytes > MAX_IPC_MESSAGE_BYTES:
            raise ValueError("IPC message size is outside the supported range")
        if self.connect_timeout_seconds <= 0 or self.request_timeout_seconds <= 0:
            raise ValueError("IPC timeouts must be positive")
        if self.startup_timeout_seconds <= 0 or self.shutdown_timeout_seconds <= 0:
            raise ValueError("daemon lifecycle timeouts must be positive")
        if (
            self.tick_seconds <= 0
            or self.max_commands_per_tick <= 0
            or self.progress_snapshot_seconds <= 0
        ):
            raise ValueError("daemon tick settings must be positive")
