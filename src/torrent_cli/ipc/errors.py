from __future__ import annotations


class IpcError(Exception):
    code = "IPC_ERROR"


class DaemonUnavailableError(IpcError):
    code = "DAEMON_UNAVAILABLE"


class IpcAuthenticationError(IpcError):
    code = "AUTHENTICATION_FAILED"


class ProtocolMismatchError(IpcError):
    code = "UNSUPPORTED_PROTOCOL"


class InvalidIpcResponseError(IpcError):
    code = "INVALID_REQUEST"


class IpcResponseLostError(IpcError):
    """Authenticated request was sent but its response was lost."""

    code = "RESPONSE_LOST"


class IpcRequestTimeoutError(IpcError):
    code = "REQUEST_TIMEOUT"


class DaemonError(IpcError):
    def __init__(
        self,
        code: str,
        message: str,
        retryable: bool = False,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details


class DaemonBusyError(DaemonError):
    def __init__(self, message: str = "Another torrent is currently active.") -> None:
        super().__init__("DAEMON_BUSY", message, retryable=True)


class ActiveDownloadLimitError(DaemonError):
    def __init__(self, active: int, maximum: int) -> None:
        super().__init__(
            "ACTIVE_DOWNLOAD_LIMIT_REACHED",
            "Maximum active torrent count has been reached.",
            retryable=True,
            details={"active": active, "maximum": maximum},
        )


class TorrentAlreadyActiveError(DaemonError):
    def __init__(self, job_id: str | None = None) -> None:
        super().__init__(
            "TORRENT_ALREADY_ACTIVE",
            "Torrent is already active.",
            retryable=False,
            details={"job_id": job_id} if job_id else None,
        )


class DaemonStartupError(DaemonError):
    def __init__(self, message: str) -> None:
        super().__init__("DAEMON_STARTUP_FAILED", message)


class DaemonShutdownError(DaemonError):
    def __init__(self, message: str) -> None:
        super().__init__("DAEMON_SHUTDOWN_FAILED", message)
