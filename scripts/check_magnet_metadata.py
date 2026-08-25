"""Development helper for checking magnet metadata discovery."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import libtorrent as lt

from torrent_cli.engine.client import TorrentEngine
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.engine.source import parse_torrent_source


def main() -> None:
    torrent_path = Path(sys.argv[1])
    params = lt.load_torrent_file(str(torrent_path))
    magnet = lt.make_magnet_uri(params)
    engine = TorrentEngine(TorrentSettings(metadata_timeout=60))
    output = torrent_path.parent / "magnet-metadata-check"
    engine.start(parse_torrent_source(magnet), output, metadata_only=True)
    try:
        for second in range(60):
            engine.process_alerts()
            progress = engine.get_progress()
            print(
                f"{second}s peers={progress.peers} metadata={engine.get_metadata() is not None}",
                flush=True,
            )
            if engine.get_metadata() is not None:
                return
            time.sleep(1)
        raise SystemExit("metadata was not received")
    finally:
        engine.shutdown()


if __name__ == "__main__":
    main()
