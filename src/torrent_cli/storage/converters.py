from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from torrent_cli.exceptions.storage import StorageError
from torrent_cli.models.job import DownloadJob, JobErrorCode, JobEvent, JobEventType, JobStatus
from torrent_cli.models.source import TorrentSourceType
from torrent_cli.storage.orm import DownloadJobORM, JobEventORM


def datetime_to_milliseconds(value: datetime) -> int:
    if value.tzinfo is None:
        raise StorageError("timestamps must be timezone-aware")
    return int(value.astimezone(UTC).timestamp() * 1000)


def milliseconds_to_datetime(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1000, tz=UTC)


def event_details_to_json(details: dict[str, Any] | None) -> str | None:
    if details is None:
        return None
    try:
        return json.dumps(details, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise StorageError(f"event details are not valid JSON: {exc}") from exc


def event_details_from_json(value: str | None) -> dict[str, Any] | None:
    if value is None:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise StorageError("stored event details are not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise StorageError("stored event details must be a JSON object")
    return parsed


def source_type_from_storage(value: str) -> TorrentSourceType:
    if value == "torrent_file":
        return TorrentSourceType.FILE
    if value == "magnet":
        return TorrentSourceType.MAGNET
    raise StorageError(f"unknown stored source type: {value}")


def status_from_storage(value: str) -> JobStatus:
    try:
        return JobStatus(value)
    except ValueError as exc:
        raise StorageError(f"unknown stored job status: {value}") from exc


def event_type_from_storage(value: str) -> JobEventType:
    try:
        return JobEventType(value)
    except ValueError as exc:
        raise StorageError(f"unknown stored event type: {value}") from exc


def error_code_from_storage(value: str | None) -> JobErrorCode | None:
    if value is None:
        return None
    try:
        return JobErrorCode(value)
    except ValueError as exc:
        raise StorageError(f"unknown stored job error code: {value}") from exc


def job_from_orm(row: DownloadJobORM) -> DownloadJob:
    return DownloadJob(
        id=row.id,
        submission_id=row.submission_id,
        source_type=source_type_from_storage(row.source_type),
        source_value=row.source_value,
        source_fingerprint=row.source_fingerprint,
        output_path=Path(row.output_path),
        status=status_from_storage(row.status),
        name=row.name,
        info_hash_v1=row.info_hash_v1,
        info_hash_v2=row.info_hash_v2,
        wanted_total_bytes=row.wanted_total_bytes,
        wanted_done_bytes=row.wanted_done_bytes,
        download_rate_bps=row.download_rate_bps,
        upload_rate_bps=row.upload_rate_bps,
        peer_count=row.peer_count,
        seed_count=row.seed_count,
        error_code=error_code_from_storage(row.error_code),
        error_message=row.error_message,
        created_at=milliseconds_to_datetime(row.created_at),
        updated_at=milliseconds_to_datetime(row.updated_at),
        started_at=(
            milliseconds_to_datetime(row.started_at) if row.started_at is not None else None
        ),
        completed_at=(
            milliseconds_to_datetime(row.completed_at) if row.completed_at is not None else None
        ),
        last_progress_at=(
            milliseconds_to_datetime(row.last_progress_at)
            if row.last_progress_at is not None
            else None
        ),
    )


def event_from_orm(row: JobEventORM) -> JobEvent:
    return JobEvent(
        id=row.id,
        job_id=row.job_id,
        event_type=event_type_from_storage(row.event_type),
        from_status=(status_from_storage(row.from_status) if row.from_status is not None else None),
        to_status=(status_from_storage(row.to_status) if row.to_status is not None else None),
        message=row.message,
        details=event_details_from_json(row.details_json),
        created_at=milliseconds_to_datetime(row.created_at),
    )
