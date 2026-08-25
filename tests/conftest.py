from __future__ import annotations

from pathlib import Path

import libtorrent as lt
import pytest


@pytest.fixture
def tiny_torrent(tmp_path: Path) -> tuple[Path, bytes]:
    payload = b"torrent-cli deterministic fixture\n"
    payload_path = tmp_path / "payload.bin"
    payload_path.write_bytes(payload)

    storage = lt.file_storage()
    storage.add_file("payload.bin", len(payload))
    creator = lt.create_torrent(storage)
    creator.piece_length = 16 * 1024
    lt.set_piece_hashes(creator, str(tmp_path))
    torrent_path = tmp_path / "fixture.torrent"
    torrent_path.write_bytes(lt.bencode(creator.generate()))
    return torrent_path, payload
