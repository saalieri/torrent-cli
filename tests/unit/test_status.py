from types import SimpleNamespace

from torrent_cli.engine.status import normalize_state, progress_from_status
from torrent_cli.models.progress import TorrentState


def make_status(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "error": "",
        "downloading_metadata": False,
        "is_seeding": False,
        "is_finished": False,
        "checking_files": False,
        "checking_resume_data": False,
        "state": "downloading",
        "downloading": True,
        "seeding": False,
        "total_wanted": 100,
        "total_wanted_done": 25,
        "progress": 0.25,
        "download_payload_rate": 20,
        "upload_payload_rate": 3,
        "num_peers": 4,
        "num_seeds": 2,
        "num_connections": 5,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_downloading_status_is_normalized() -> None:
    status = make_status()
    progress = progress_from_status(status, has_metadata=True)
    assert normalize_state(status, True) is TorrentState.DOWNLOADING
    assert progress.progress == 0.25
    assert progress.downloaded_bytes == 25


def test_metadata_status_is_distinct() -> None:
    assert (
        normalize_state(make_status(downloading_metadata=True), False)
        is TorrentState.FETCHING_METADATA
    )
