from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.models.job import JobStatus
from torrent_cli.models.progress import DownloadProgress, TorrentState
from torrent_cli.models.source import TorrentSourceType

if TYPE_CHECKING:
    from torrent_cli.engine.handles import TorrentHandleRef


@dataclass(frozen=True)
class TorrentIdentity:
    """Normalized info-hash identity for an active torrent."""

    info_hash_v1: str | None = None
    info_hash_v2: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("info_hash_v1", "info_hash_v2"):
            value = getattr(self, field_name)
            if value is not None:
                normalized = value.strip().lower()
                object.__setattr__(self, field_name, normalized or None)
        if not self.info_hash_v1 and not self.info_hash_v2:
            raise ValueError("a torrent identity requires a v1 or v2 hash")

    @property
    def values(self) -> tuple[str, ...]:
        return tuple(value for value in (self.info_hash_v1, self.info_hash_v2) if value)


@dataclass(frozen=True)
class ActiveJobSnapshot:
    job_id: str
    name: str | None
    status: JobStatus
    progress: float | None
    wanted_done_bytes: int
    wanted_total_bytes: int | None
    download_rate_bps: int
    upload_rate_bps: int
    peer_count: int
    seed_count: int
    eta_seconds: int | None
    sampled_at: int
    display_state: str | None = None

    @classmethod
    def from_progress(
        cls,
        job_id: str,
        name: str | None,
        status: JobStatus,
        progress: DownloadProgress,
        sampled_at: int,
    ) -> ActiveJobSnapshot:
        total = progress.total_bytes if progress.total_bytes > 0 else None
        percentage = progress.progress if total is not None else None
        eta = None
        if total is not None and progress.download_rate > 0:
            eta = max(
                0,
                int(
                    (max(total - progress.downloaded_bytes, 0) + progress.download_rate - 1)
                    / progress.download_rate
                ),
            )
        if progress.state is TorrentState.CHECKING:
            display_state = "checking"
        elif status is JobStatus.VALIDATING:
            display_state = "validating"
        elif status is JobStatus.FETCHING_METADATA:
            display_state = "metadata"
        else:
            display_state = "downloading"
        return cls(
            job_id=job_id,
            name=name,
            status=status,
            progress=percentage,
            wanted_done_bytes=max(progress.downloaded_bytes, 0),
            wanted_total_bytes=total,
            download_rate_bps=max(progress.download_rate, 0),
            upload_rate_bps=max(progress.upload_rate, 0),
            peer_count=max(progress.peers, 0),
            seed_count=max(progress.seeds, 0),
            eta_seconds=eta,
            sampled_at=sampled_at,
            display_state=display_state,
        )


@dataclass(frozen=True)
class AggregateDownloadStats:
    active_count: int
    total_download_rate_bps: int
    total_upload_rate_bps: int
    total_peers: int
    total_seeds: int


@dataclass
class ActiveTorrentRuntime:
    """Ephemeral state owned by the daemon for one accepted job."""

    job_id: str
    source_value: str
    source_type: TorrentSourceType
    output_path: Path
    settings: TorrentSettings
    debug: bool = False
    phase: JobStatus = JobStatus.CREATED
    handle_ref: "TorrentHandleRef | None" = None  # noqa: UP037
    identity: TorrentIdentity | None = None
    metadata_started: float | None = None
    last_persisted: float = 0.0
    last_sampled: float = 0.0
    snapshot: ActiveJobSnapshot | None = None
    terminal: bool = False
    tracker_warnings_seen: set[str] = field(default_factory=set)
    root_name: str | None = None
    display_name: str | None = None
    name_loaded: bool = False


# Milestone 2 exposed this name internally; retain the import alias while the
# domain model uses the explicit Milestone 3 name.
ActiveDownloadSnapshot = ActiveJobSnapshot
