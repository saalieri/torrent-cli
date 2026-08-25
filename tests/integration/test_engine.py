from __future__ import annotations

import time
from pathlib import Path

from torrent_cli.engine.client import TorrentEngine, metadata_from_info
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.engine.source import parse_torrent_source
from torrent_cli.models.progress import TorrentState


def test_torrent_metadata_and_existing_payload_complete(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path
) -> None:
    torrent_path, payload = tiny_torrent
    output = tmp_path / "output"
    output.mkdir()
    (output / "payload.bin").write_bytes(payload)

    engine = TorrentEngine(TorrentSettings())
    source = parse_torrent_source(str(torrent_path))
    engine.start(source, output)
    try:
        assert engine.get_metadata() is not None
        deadline = time.monotonic() + 5
        while not engine.is_complete() and time.monotonic() < deadline:
            engine.process_alerts()
            time.sleep(0.1)
        assert engine.is_complete()
        assert engine.get_progress().state is TorrentState.COMPLETED
    finally:
        engine.shutdown()


def test_metadata_normalization_preserves_hashes(tiny_torrent: tuple[Path, bytes]) -> None:
    import libtorrent as lt

    torrent_path, _ = tiny_torrent
    metadata = metadata_from_info(lt.load_torrent_file(str(torrent_path)).ti)
    assert metadata.total_size > 0
    assert metadata.info_hashes.v1 is not None
    assert metadata.info_hashes.v2 is not None
