from datetime import UTC, datetime
from pathlib import Path

from torrent_cli.models.job import DownloadJob, JobEvent, JobEventType, JobStatus
from torrent_cli.models.source import TorrentSourceType
from torrent_cli.utils.job_output import event_to_dict, job_to_dict


def test_job_json_mapping_redacts_private_source_value() -> None:
    job = DownloadJob(
        id="12345678-1234-4234-8234-123456789012",
        source_type=TorrentSourceType.MAGNET,
        source_value="magnet:?xt=urn:btih:private&tr=http://user:secret@example.test/key",
        source_fingerprint="a" * 64,
        output_path=Path("out"),
        status=JobStatus.DOWNLOADING,
        name="Example",
        info_hash_v1="a" * 40,
        info_hash_v2=None,
        wanted_total_bytes=100,
        wanted_done_bytes=25,
        download_rate_bps=10,
        upload_rate_bps=0,
        peer_count=1,
        seed_count=1,
        error_code=None,
        error_message=None,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        started_at=None,
        completed_at=None,
        last_progress_at=None,
    )
    rendered = str(job_to_dict(job))
    assert "magnet:?" not in rendered
    assert "secret" not in rendered
    assert job_to_dict(job)["progress"] == 0.25


def test_event_mapping_is_stable() -> None:
    event = JobEvent(
        id=1,
        job_id="job",
        event_type=JobEventType.TRACKER_WARNING,
        from_status=JobStatus.DOWNLOADING,
        to_status=None,
        message="tracker warning",
        details={"recoverable": True},
        created_at=datetime.now(UTC),
    )
    mapped = event_to_dict(event)
    assert mapped["event_type"] == "TRACKER_WARNING"
    assert mapped["from_status"] == "downloading"
