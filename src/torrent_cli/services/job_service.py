from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

from torrent_cli.models.job import DownloadJob, JobEvent, JobEventType, JobStatus
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.utils.job_sources import JobSubmission


class JobService:
    def __init__(self, repository: JobRepository) -> None:
        self.repository = repository

    def create(self, submission: JobSubmission) -> DownloadJob:
        now = datetime.now(UTC)
        job = DownloadJob(
            id=str(uuid.uuid4()),
            source_type=submission.source_type,
            source_value=submission.source_value,
            source_fingerprint=submission.source_fingerprint,
            output_path=Path(submission.output_path),
            status=JobStatus.CREATED,
            name=None,
            info_hash_v1=None,
            info_hash_v2=None,
            wanted_total_bytes=None,
            wanted_done_bytes=0,
            download_rate_bps=0,
            upload_rate_bps=0,
            peer_count=0,
            seed_count=0,
            error_code=None,
            error_message=None,
            created_at=now,
            updated_at=now,
            started_at=None,
            completed_at=None,
            last_progress_at=None,
        )
        event = JobEvent(
            id=0,
            job_id=job.id,
            event_type=JobEventType.JOB_CREATED,
            from_status=None,
            to_status=JobStatus.CREATED,
            message="Job created",
            details=None,
            created_at=now,
        )
        return self.repository.create(job, event)
