from __future__ import annotations

from pathlib import Path

import libtorrent as lt

from torrent_cli.exceptions.torrent import InvalidMagnetError, InvalidTorrentError
from torrent_cli.models.source import TorrentSource, TorrentSourceType


def parse_torrent_source(value: str) -> TorrentSource:
    """Normalize one CLI source into a typed file or magnet source."""

    if value.lower().startswith("magnet:?"):
        try:
            lt.parse_magnet_uri(value)
        except Exception as exc:  # native binding raises several exception types
            raise InvalidMagnetError(f"unable to parse magnet URI: {exc}") from exc
        return TorrentSource(TorrentSourceType.MAGNET, value)

    path = Path(value).expanduser()
    try:
        exists = path.exists()
        is_file = path.is_file()
    except OSError as exc:
        raise InvalidTorrentError(f"unable to inspect torrent source {path}: {exc}") from exc
    if not exists:
        raise InvalidTorrentError(f"torrent file does not exist: {path}")
    if not is_file:
        raise InvalidTorrentError(f"torrent source is not a regular file: {path}")
    try:
        with path.open("rb"):
            pass
        lt.load_torrent_file(str(path))
    except Exception as exc:  # native binding raises several exception types
        raise InvalidTorrentError(f"unable to parse torrent metadata in {path}: {exc}") from exc
    return TorrentSource(TorrentSourceType.FILE, path.resolve())
