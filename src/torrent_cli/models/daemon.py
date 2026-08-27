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
    active_job_id: str | None
