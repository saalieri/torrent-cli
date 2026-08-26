from __future__ import annotations

from pathlib import Path

import libtorrent as lt

from torrent_cli.engine.client import metadata_from_info
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.services.download import DownloadService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository


def test_torrent_download_persists_metadata_progress_and_completion(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path
) -> None:
    torrent_path, payload = tiny_torrent
    output = tmp_path / "download"
    output.mkdir()
    (output / "payload.bin").write_bytes(payload)
    database = Database(tmp_path / "app-data" / "data" / "torrent.db")
    database.initialize()
    try:
        result = DownloadService(database).execute(str(torrent_path), output, TorrentSettings())
        job = JobRepository(database).get(result.job_id)
        assert job is not None
        assert job.status.value == "completed"
        assert job.name == "payload.bin"
        assert job.wanted_total_bytes == len(payload)
        assert job.wanted_done_bytes == len(payload)
        assert job.completed_at is not None
        metadata = metadata_from_info(lt.load_torrent_file(str(torrent_path)).ti)
        assert job.info_hash_v1 == metadata.info_hashes.v1
        assert job.info_hash_v2 == metadata.info_hashes.v2
        event_types = [
            event.event_type.value for event in EventRepository(database).list_for_job(job.id)
        ]
        assert event_types == [
            "JOB_CREATED",
            "VALIDATION_STARTED",
            "METADATA_RECEIVED",
            "DOWNLOAD_STARTED",
            "DOWNLOAD_COMPLETED",
        ]
    finally:
        database.dispose()
