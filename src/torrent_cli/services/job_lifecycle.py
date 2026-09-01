from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from torrent_cli.exceptions.storage import InvalidStateTransitionError
from torrent_cli.models.job import DownloadJob, JobErrorCode, JobEvent, JobEventType, JobStatus
from torrent_cli.models.progress import DownloadProgress
from torrent_cli.models.torrent import TorrentMetadata
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository

ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    # Accepted daemon jobs may be interrupted before the first validation tick
    # (for example when the daemon is stopped immediately after submission).
    JobStatus.CREATED: frozenset({JobStatus.VALIDATING, JobStatus.FAILED, JobStatus.INTERRUPTED}),
    JobStatus.VALIDATING: frozenset(
        {
            JobStatus.FETCHING_METADATA,
            JobStatus.DOWNLOADING,
            JobStatus.FAILED,
            JobStatus.INTERRUPTED,
        }
    ),
    JobStatus.FETCHING_METADATA: frozenset(
        {JobStatus.DOWNLOADING, JobStatus.FAILED, JobStatus.INTERRUPTED}
    ),
    JobStatus.DOWNLOADING: frozenset(
        {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.INTERRUPTED}
    ),
    JobStatus.INTERRUPTED: frozenset(),
    JobStatus.COMPLETED: frozenset(),
    JobStatus.FAILED: frozenset(),
    JobStatus.QUEUED: frozenset(),
    JobStatus.PAUSED: frozenset(),
    JobStatus.CANCELLED: frozenset(),
}


class JobLifecycleService:
    def __init__(
        self,
        jobs: JobRepository,
        events: EventRepository,
        logger: logging.Logger | None = None,
    ) -> None:
        self.jobs = jobs
        self.events = events
        self.logger = logger or logging.getLogger("torrent_cli")

    def transition(
        self,
        job: DownloadJob,
        new_status: JobStatus,
        event_type: JobEventType,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> DownloadJob:
        if new_status not in ALLOWED_TRANSITIONS.get(job.status, frozenset()):
            raise InvalidStateTransitionError(
                f"invalid job transition: {job.status.value} to {new_status.value}"
            )
        event = JobEvent(
            id=0,
            job_id=job.id,
            event_type=event_type,
            from_status=job.status,
            to_status=new_status,
            message=message,
            details=details,
            created_at=datetime.now(UTC),
        )
        updated = self.jobs.transition(job.id, job.status, new_status, event)
        self.logger.debug(
            "job %s state transition %s -> %s",
            job.id,
            job.status.value,
            new_status.value,
        )
        return updated

    def add_event(
        self,
        job_id: str,
        event_type: JobEventType,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.events.add(
            JobEvent(
                id=0,
                job_id=job_id,
                event_type=event_type,
                from_status=None,
                to_status=None,
                message=message,
                details=details,
                created_at=datetime.now(UTC),
            )
        )

    def metadata(self, job: DownloadJob, metadata: TorrentMetadata) -> DownloadJob:
        event = JobEvent(
            id=0,
            job_id=job.id,
            event_type=JobEventType.METADATA_RECEIVED,
            from_status=job.status,
            to_status=job.status,
            message="Torrent metadata received",
            details=None,
            created_at=datetime.now(UTC),
        )
        return self.jobs.update_metadata(job.id, metadata, event)

    def progress(self, job: DownloadJob, progress: DownloadProgress) -> DownloadJob:
        return self.jobs.update_progress(job.id, progress)

    def complete(self, job: DownloadJob, progress: DownloadProgress | None) -> DownloadJob:
        event = JobEvent(
            id=0,
            job_id=job.id,
            event_type=JobEventType.DOWNLOAD_COMPLETED,
            from_status=job.status,
            to_status=JobStatus.COMPLETED,
            message="Download completed",
            details=None,
            created_at=datetime.now(UTC),
        )
        return self.jobs.transition(
            job.id, job.status, JobStatus.COMPLETED, event, progress=progress
        )

    def fail(
        self,
        job: DownloadJob,
        code: JobErrorCode,
        message: str,
        progress: DownloadProgress | None = None,
    ) -> DownloadJob:
        event = JobEvent(
            id=0,
            job_id=job.id,
            event_type=JobEventType.DOWNLOAD_FAILED,
            from_status=job.status,
            to_status=JobStatus.FAILED,
            message=message,
            details={"error_code": code.value},
            created_at=datetime.now(UTC),
        )
        return self.jobs.fail(job.id, job.status, code, message, event, progress)

    def interrupt(
        self,
        job: DownloadJob,
        progress: DownloadProgress | None = None,
        *,
        event_type: JobEventType = JobEventType.DOWNLOAD_INTERRUPTED,
        message: str = "Download interrupted by user",
    ) -> DownloadJob:
        event = JobEvent(
            id=0,
            job_id=job.id,
            event_type=event_type,
            from_status=job.status,
            to_status=JobStatus.INTERRUPTED,
            message=message,
            details=None,
            created_at=datetime.now(UTC),
        )
        return self.jobs.interrupt(job.id, job.status, event, progress)
