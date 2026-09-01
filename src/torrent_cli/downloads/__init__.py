"""Concurrent torrent runtime management."""

from torrent_cli.downloads.manager import ConcurrentDownloadManager
from torrent_cli.downloads.models import (
    ActiveDownloadSnapshot,
    ActiveJobSnapshot,
    ActiveTorrentRuntime,
    AggregateDownloadStats,
    TorrentIdentity,
)
from torrent_cli.downloads.registry import ActiveDownloadRegistry
from torrent_cli.downloads.settings import DownloadConcurrencySettings

__all__ = [
    "ActiveDownloadSnapshot",
    "ActiveJobSnapshot",
    "ActiveTorrentRuntime",
    "AggregateDownloadStats",
    "TorrentIdentity",
    "ActiveDownloadRegistry",
    "ConcurrentDownloadManager",
    "DownloadConcurrencySettings",
]
