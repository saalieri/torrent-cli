from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from torrent_cli.models.job import DownloadJob, JobErrorCode, JobEvent, JobEventType, JobStatus
from torrent_cli.models.source import TorrentSourceType


def _timestamp(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def job_to_dict(job: DownloadJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "name": job.name,
        "source_type": job.source_type.storage_value,
        "source_fingerprint": job.source_fingerprint,
        "output_path": str(job.output_path),
        "status": job.status.value,
        "progress": job.progress,
        "wanted_done_bytes": job.wanted_done_bytes,
        "wanted_total_bytes": job.wanted_total_bytes,
        "download_rate_bps": job.download_rate_bps,
        "upload_rate_bps": job.upload_rate_bps,
        "peer_count": job.peer_count,
        "seed_count": job.seed_count,
        "info_hash_v1": job.info_hash_v1,
        "info_hash_v2": job.info_hash_v2,
        "error_code": job.error_code.value if job.error_code is not None else None,
        "error_message": job.error_message,
        "created_at": _timestamp(job.created_at),
        "updated_at": _timestamp(job.updated_at),
        "started_at": _timestamp(job.started_at),
        "completed_at": _timestamp(job.completed_at),
        "last_progress_at": _timestamp(job.last_progress_at),
    }


def event_to_dict(event: JobEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "job_id": event.job_id,
        "event_type": event.event_type.value,
        "from_status": event.from_status.value if event.from_status else None,
        "to_status": event.to_status.value if event.to_status else None,
        "message": event.message,
        "details": event.details,
        "created_at": _timestamp(event.created_at),
    }


def jobs_json(jobs: list[DownloadJob]) -> str:
    return json.dumps([job_to_dict(job) for job in jobs], indent=2)


def status_json(job: DownloadJob, events: list[JobEvent] | None = None) -> str:
    result = job_to_dict(job)
    if events is not None:
        result["events"] = [event_to_dict(event) for event in events]
    return json.dumps(result, indent=2)


def job_from_dict(value: dict[str, Any]) -> DownloadJob:
    def dt(key: str) -> datetime | None:
        raw = value.get(key)
        return datetime.fromisoformat(raw) if raw else None

    def required_dt(key: str) -> datetime:
        parsed = dt(key)
        if parsed is None:
            raise ValueError(f"job payload is missing {key}")
        return parsed

    return DownloadJob(
        id=str(value["id"]),
        source_type=(
            TorrentSourceType.FILE
            if value["source_type"] == "torrent_file"
            else TorrentSourceType.MAGNET
        ),
        source_value="",
        source_fingerprint=str(value.get("source_fingerprint", "")),
        output_path=Path(value.get("output_path", "")),
        status=JobStatus(value["status"]),
        name=value.get("name"),
        info_hash_v1=value.get("info_hash_v1"),
        info_hash_v2=value.get("info_hash_v2"),
        wanted_total_bytes=value.get("wanted_total_bytes"),
        wanted_done_bytes=int(value.get("wanted_done_bytes", 0)),
        download_rate_bps=int(value.get("download_rate_bps", 0)),
        upload_rate_bps=int(value.get("upload_rate_bps", 0)),
        peer_count=int(value.get("peer_count", 0)),
        seed_count=int(value.get("seed_count", 0)),
        error_code=JobErrorCode(value["error_code"]) if value.get("error_code") else None,
        error_message=value.get("error_message"),
        created_at=required_dt("created_at"),
        updated_at=required_dt("updated_at"),
        started_at=dt("started_at"),
        completed_at=dt("completed_at"),
        last_progress_at=dt("last_progress_at"),
        submission_id=value.get("submission_id"),
    )


def event_from_dict(value: dict[str, Any]) -> JobEvent:
    return JobEvent(
        id=int(value["id"]),
        job_id=str(value["job_id"]),
        event_type=JobEventType(value["event_type"]),
        from_status=JobStatus(value["from_status"]) if value.get("from_status") else None,
        to_status=JobStatus(value["to_status"]) if value.get("to_status") else None,
        message=value.get("message"),
        details=value.get("details"),
        created_at=datetime.fromisoformat(value["created_at"]),
    )
