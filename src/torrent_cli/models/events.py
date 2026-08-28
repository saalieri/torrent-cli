from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from torrent_cli.engine.handles import TorrentHandleRef


class EventSeverity(StrEnum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    FATAL = "fatal"


class EngineEventType(StrEnum):
    SESSION_STARTED = "session_started"
    TORRENT_ADDED = "torrent_added"
    METADATA_WAITING = "metadata_waiting"
    METADATA_RECEIVED = "metadata_received"
    METADATA_FAILED = "metadata_failed"
    TRACKER_WARNING = "tracker_warning"
    TRACKER_ERROR = "tracker_error"
    PEER_DISCOVERED = "peer_discovered"
    DOWNLOAD_STARTED = "download_started"
    DOWNLOAD_PROGRESS = "download_progress"
    DOWNLOAD_COMPLETED = "download_completed"
    TORRENT_ERROR = "torrent_error"
    SESSION_STOPPING = "session_stopping"
    ALERTS_DROPPED = "alerts_dropped"
    WARNING = "warning"
    DEBUG = "debug"


@dataclass(frozen=True)
class EngineEvent:
    kind: EngineEventType
    severity: EventSeverity
    message: str
    occurred_at: datetime
    handle_ref: "TorrentHandleRef | None" = None
    job_id: str | None = None

    @classmethod
    def now(
        cls,
        kind: EngineEventType,
        severity: EventSeverity,
        message: str,
        handle_ref: "TorrentHandleRef | None" = None,
        job_id: str | None = None,
    ) -> "EngineEvent":
        return cls(kind, severity, message, datetime.now(UTC), handle_ref, job_id)
