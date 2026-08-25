class TorrentCliError(Exception):
    """Base class for expected user-facing errors."""


class ConfigurationError(TorrentCliError):
    pass


class InvalidTorrentError(TorrentCliError):
    pass


class InvalidMagnetError(TorrentCliError):
    pass


class OutputDirectoryError(TorrentCliError):
    pass


class InsufficientDiskSpaceError(TorrentCliError):
    def __init__(self, required: int, available: int) -> None:
        self.required = required
        self.available = available
        super().__init__(
            f"insufficient disk space: required {required} bytes, available {available} bytes"
        )


class MetadataUnavailableError(TorrentCliError):
    pass


class TorrentEngineError(TorrentCliError):
    pass
