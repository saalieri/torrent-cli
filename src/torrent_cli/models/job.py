from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from torrent_cli.models.source import TorrentSourceType


class JobStatus(StrEnum):
    CREATED = "created"
    VALIDATING = "validating"
    FETCHING_METADATA = "fetching_metadata"
    DOWNLOADING = "downloading"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    FAILED = "failed"
    QUEUED = "queued"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class JobEventType(StrEnum):
    JOB_CREATED = "JOB_CREATED"
    VALIDATION_STARTED = "VALIDATION_STARTED"
    METADATA_FETCH_STARTED = "METADATA_FETCH_STARTED"
    METADATA_RECEIVED = "METADATA_RECEIVED"
    DOWNLOAD_STARTED = "DOWNLOAD_STARTED"
    DOWNLOAD_INTERRUPTED = "DOWNLOAD_INTERRUPTED"
    DOWNLOAD_COMPLETED = "DOWNLOAD_COMPLETED"
    DOWNLOAD_FAILED = "DOWNLOAD_FAILED"
    TRACKER_WARNING = "TRACKER_WARNING"
    JOB_SUBMITTED_TO_DAEMON = "JOB_SUBMITTED_TO_DAEMON"
    DAEMON_DOWNLOAD_STARTED = "DAEMON_DOWNLOAD_STARTED"
    DAEMON_SHUTDOWN_INTERRUPTED_JOB = "DAEMON_SHUTDOWN_INTERRUPTED_JOB"
    STALE_JOB_RECONCILED = "STALE_JOB_RECONCILED"


class JobErrorCode(StrEnum):
    INVALID_TORRENT = "INVALID_TORRENT"
    INVALID_MAGNET = "INVALID_MAGNET"
    OUTPUT_DIRECTORY_ERROR = "OUTPUT_DIRECTORY_ERROR"
    INSUFFICIENT_DISK_SPACE = "INSUFFICIENT_DISK_SPACE"
    METADATA_TIMEOUT = "METADATA_TIMEOUT"
    TORRENT_ENGINE_ERROR = "TORRENT_ENGINE_ERROR"
    TORRENT_ALREADY_ACTIVE = "TORRENT_ALREADY_ACTIVE"
    DATABASE_ERROR = "DATABASE_ERROR"
    UNKNOWN_ERROR = "UNKNOWN_ERROR"


@dataclass(frozen=True)
class DownloadJob:
    id: str
    source_type: TorrentSourceType
    source_value: str
    source_fingerprint: str
    output_path: Path
    status: JobStatus
    name: str | None
    info_hash_v1: str | None
    info_hash_v2: str | None
    wanted_total_bytes: int | None
    wanted_done_bytes: int
    download_rate_bps: int
    upload_rate_bps: int
    peer_count: int
    seed_count: int
    error_code: JobErrorCode | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    last_progress_at: datetime | None
    submission_id: str | None = None

    @property
    def progress(self) -> float | None:
        if self.wanted_total_bytes is None:
            return None
        if self.wanted_total_bytes == 0:
            return 1.0
        return min(max(self.wanted_done_bytes / self.wanted_total_bytes, 0.0), 1.0)


@dataclass(frozen=True)
class JobEvent:
    id: int
    job_id: str
    event_type: JobEventType
    from_status: JobStatus | None
    to_status: JobStatus | None
    message: str | None
    details: dict[str, Any] | None
    created_at: datetime
