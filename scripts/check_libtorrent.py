"""Development smoke test for the native libtorrent binding."""

from __future__ import annotations

import tempfile
from pathlib import Path

import libtorrent as lt


def main() -> None:
    print(f"libtorrent: {lt.version}")
    session = lt.session({"listen_interfaces": "0.0.0.0:0,[::]:0"})
    print(f"session created; listening={session.is_listening()}")

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        payload = root / "smoke.bin"
        payload.write_bytes(b"torrent-cli smoke test\n")
        storage = lt.file_storage()
        storage.add_file("smoke.bin", payload.stat().st_size)
        creator = lt.create_torrent(storage)
        creator.piece_length = 16 * 1024
        lt.set_piece_hashes(creator, str(root))
        torrent = lt.torrent_info(creator.generate())
        print(f"torrent parsed: {torrent.name()} ({torrent.total_size()} bytes)")

        params = lt.add_torrent_params()
        params.ti = torrent
        magnet = lt.make_magnet_uri(params)
        parsed = lt.parse_magnet_uri(magnet)
        print(f"magnet parsed: {parsed.info_hashes}")

    session.pause()
    del session
    print("session stopped successfully")


if __name__ == "__main__":
    main()
