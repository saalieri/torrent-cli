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


class IpcRequestTimeoutError(IpcError):
    code = "REQUEST_TIMEOUT"


class DaemonError(IpcError):
    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class DaemonBusyError(DaemonError):
    def __init__(self, message: str = "Another torrent is currently active.") -> None:
        super().__init__("DAEMON_BUSY", message, retryable=True)


class DaemonStartupError(DaemonError):
    def __init__(self, message: str) -> None:
        super().__init__("DAEMON_STARTUP_FAILED", message)


class DaemonShutdownError(DaemonError):
    def __init__(self, message: str) -> None:
        super().__init__("DAEMON_SHUTDOWN_FAILED", message)
