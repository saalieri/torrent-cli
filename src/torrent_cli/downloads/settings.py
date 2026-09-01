from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DownloadConcurrencySettings:
    """Daemon admission limits for concurrently active torrent runtimes."""

    max_active_downloads: int = 3

    def __post_init__(self) -> None:
        if not 1 <= self.max_active_downloads <= 32:
            raise ValueError("max_active_downloads must be between 1 and 32")
