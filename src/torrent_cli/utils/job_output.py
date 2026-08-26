from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from torrent_cli.models.job import DownloadJob, JobEvent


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
        "error_code": job.error_code,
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
