from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TorrentHandleRef:
    """Opaque application reference for a libtorrent handle."""

    internal_id: str
