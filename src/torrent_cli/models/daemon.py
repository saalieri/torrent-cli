from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


class DaemonState(StrEnum):
    """Lifecycle states exposed by the local daemon status API."""

    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"


@dataclass
class DaemonRuntimeState:
    state: DaemonState
    instance_id: UUID
    started_at: datetime
    active_job_ids: tuple[str, ...]
    max_active_downloads: int
    download_rate_bps: int = 0
    upload_rate_bps: int = 0
    peer_count: int = 0
    seed_count: int = 0
