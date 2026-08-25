from pathlib import Path

import pytest

from torrent_cli.engine.source import parse_torrent_source
from torrent_cli.exceptions.torrent import InvalidMagnetError, InvalidTorrentError
from torrent_cli.models.source import TorrentSourceType


def test_parse_torrent_file(tiny_torrent: tuple[Path, bytes]) -> None:
    torrent, _ = tiny_torrent
    source = parse_torrent_source(str(torrent))
    assert source.type is TorrentSourceType.FILE
    assert source.value == torrent.resolve()


def test_parse_magnet() -> None:
    source = parse_torrent_source("magnet:?xt=urn:btih:0123456789012345678901234567890123456789")
    assert source.type is TorrentSourceType.MAGNET


def test_missing_file_is_invalid(tmp_path: Path) -> None:
    with pytest.raises(InvalidTorrentError):
        parse_torrent_source(str(tmp_path / "missing.torrent"))


def test_invalid_magnet_is_invalid() -> None:
    with pytest.raises(InvalidMagnetError):
        parse_torrent_source("magnet:?dn=missing-info-hash")


def test_extension_is_only_a_hint(tiny_torrent: tuple[Path, bytes]) -> None:
    torrent, _ = tiny_torrent
    renamed = torrent.with_suffix(".data")
    renamed.write_bytes(torrent.read_bytes())
    assert parse_torrent_source(str(renamed)).type is TorrentSourceType.FILE
