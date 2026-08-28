from __future__ import annotations

from pathlib import Path

import libtorrent as lt

from torrent_cli.engine.client import TorrentEngine
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.engine.source import parse_torrent_source


def _make_fixture(root: Path, name: str, payload: bytes) -> tuple[Path, Path]:
    payload_path = root / f"{name}.bin"
    payload_path.write_bytes(payload)
    storage = lt.file_storage()
    storage.add_file(payload_path.name, len(payload))
    creator = lt.create_torrent(storage)
    creator.piece_length = 16 * 1024
    lt.set_piece_hashes(creator, str(root))
    torrent_path = root / f"{name}.torrent"
    torrent_path.write_bytes(lt.bencode(creator.generate()))
    return torrent_path, payload_path


def test_three_handles_share_one_engine_session_and_clean_up(tmp_path: Path) -> None:
    fixtures = [
        _make_fixture(tmp_path, "alpha", b"alpha" * 4096),
        _make_fixture(tmp_path, "bravo", b"bravo" * 4096),
        _make_fixture(tmp_path, "charlie", b"charlie" * 4096),
    ]
    engine = TorrentEngine(TorrentSettings(), persistent=True)
    refs = []
    try:
        session = engine._session
        for index, (torrent_path, payload_path) in enumerate(fixtures):
            output = tmp_path / f"output-{index}"
            output.mkdir()
            (output / payload_path.name).write_bytes(payload_path.read_bytes())
            ref = engine.add(
                job_id=f"job-{index}",
                source=parse_torrent_source(str(torrent_path)),
                output_directory=output,
                settings=TorrentSettings(),
            )
            refs.append(ref)
            assert engine._session is session

        assert len(engine.all_handles()) == 3
        assert len({ref.internal_id for ref in refs}) == 3
        assert [engine.get_metadata(ref).name for ref in refs] == [
            "alpha.bin",
            "bravo.bin",
            "charlie.bin",
        ]
    finally:
        for ref in refs:
            engine.remove(ref)
        assert not engine.all_handles()
        assert all(
            (tmp_path / f"output-{index}" / payload.name).exists()
            for index, (_, payload) in enumerate(fixtures)
        )
        engine.shutdown()
