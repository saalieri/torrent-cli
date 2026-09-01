from __future__ import annotations

from torrent_cli.models.job import DownloadJob, JobEvent, JobStatus
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository


class JobQueryService:
    def __init__(self, jobs: JobRepository, events: EventRepository) -> None:
        self.jobs = jobs
        self.events = events

    def list_jobs(self, status: JobStatus | None = None, limit: int = 50) -> list[DownloadJob]:
        return self.jobs.list(status, limit)

    def list_history(self, status: JobStatus | None = None, limit: int = 50) -> list[DownloadJob]:
        return self.jobs.list_history(status, limit)

    def get_job(self, identifier: str) -> DownloadJob:
        return self.jobs.get_by_identifier(identifier)

    def events_for(self, job_id: str) -> list[JobEvent]:
        return self.events.list_for_job(job_id)
