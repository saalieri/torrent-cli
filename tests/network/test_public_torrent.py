from __future__ import annotations

import os
import time
from pathlib import Path

import libtorrent as lt
import pytest

from torrent_cli.engine.client import TorrentEngine
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.engine.source import parse_torrent_source
from torrent_cli.models.events import EventSeverity


def _magnet_for_file(path: Path) -> str:
    params = lt.load_torrent_file(str(path))
    return lt.make_magnet_uri(params)


def _download(source_value: str, output: Path) -> int:
    settings = TorrentSettings(metadata_timeout=300.0)
    source = parse_torrent_source(source_value)
    engine = TorrentEngine(settings)
    engine.start(source, output)
    deadline = time.monotonic() + 60 * 60
    last_report = 0.0
    try:
        metadata = engine.get_metadata()
        while metadata is None:
            events = engine.process_alerts()
            fatal = next((event for event in events if event.severity is EventSeverity.FATAL), None)
            if fatal is not None:
                raise RuntimeError(fatal.message)
            if time.monotonic() >= deadline:
                raise TimeoutError("metadata timeout")
            if time.monotonic() - last_report >= 10:
                print(f"metadata: peers={engine.get_progress().peers}", flush=True)
                last_report = time.monotonic()
            time.sleep(1)
            metadata = engine.get_metadata()
        engine.enable_payload_download()
        while not engine.is_complete():
            events = engine.process_alerts()
            fatal = next((event for event in events if event.severity is EventSeverity.FATAL), None)
            if fatal is not None:
                raise RuntimeError(fatal.message)
            if time.monotonic() >= deadline:
                raise TimeoutError("download timeout")
            if time.monotonic() - last_report >= 10:
                progress = engine.get_progress()
                print(
                    f"download: {progress.progress:.1%} "
                    f"{progress.download_rate} B/s peers={progress.peers}",
                    flush=True,
                )
                last_report = time.monotonic()
            time.sleep(1)
        return metadata.total_size
    finally:
        engine.shutdown()


@pytest.mark.network
def test_official_torrent_and_derived_magnet_download(tmp_path: Path) -> None:
    torrent_value = os.environ.get("TORRENT_TEST_FILE")
    if not torrent_value:
        pytest.skip("set TORRENT_TEST_FILE to an official legal .torrent fixture")
    torrent_path = Path(torrent_value).expanduser().resolve()
    if not torrent_path.is_file():
        pytest.fail(f"TORRENT_TEST_FILE is not a file: {torrent_path}")

    file_output = tmp_path / "file-download"
    file_size = _download(str(torrent_path), file_output)
    magnet_output = tmp_path / "magnet-download"
    magnet_size = _download(_magnet_for_file(torrent_path), magnet_output)
    assert file_size == magnet_size
    file_bytes = sum(path.stat().st_size for path in file_output.rglob("*") if path.is_file())
    magnet_bytes = sum(path.stat().st_size for path in magnet_output.rglob("*") if path.is_file())
    assert file_bytes >= file_size
    assert magnet_bytes >= magnet_size
