from __future__ import annotations

from torrent_cli.exceptions.storage import StorageError
from torrent_cli.exceptions.torrent import (
    ConfigurationError,
    InsufficientDiskSpaceError,
    InvalidMagnetError,
    InvalidTorrentError,
    MetadataUnavailableError,
    OutputDirectoryError,
    TorrentCliError,
    TorrentEngineError,
)
from torrent_cli.models.job import JobErrorCode


def error_code_for(error: BaseException) -> JobErrorCode:
    """Map runtime failures to stable persisted job error codes."""

    if isinstance(error, InvalidTorrentError):
        return JobErrorCode.INVALID_TORRENT
    if isinstance(error, InvalidMagnetError):
        return JobErrorCode.INVALID_MAGNET
    if isinstance(error, OutputDirectoryError):
        return JobErrorCode.OUTPUT_DIRECTORY_ERROR
    if isinstance(error, InsufficientDiskSpaceError):
        return JobErrorCode.INSUFFICIENT_DISK_SPACE
    if isinstance(error, MetadataUnavailableError):
        return JobErrorCode.METADATA_TIMEOUT
    if isinstance(error, TorrentEngineError):
        if "already active" in str(error).lower():
            return JobErrorCode.TORRENT_ALREADY_ACTIVE
        return JobErrorCode.TORRENT_ENGINE_ERROR
    if isinstance(error, StorageError):
        return JobErrorCode.DATABASE_ERROR
    if isinstance(error, ConfigurationError):
        return JobErrorCode.UNKNOWN_ERROR
    if isinstance(error, TorrentCliError):
        return JobErrorCode.UNKNOWN_ERROR
    return JobErrorCode.UNKNOWN_ERROR
