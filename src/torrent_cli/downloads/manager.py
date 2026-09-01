from __future__ import annotations

from collections.abc import Callable

from torrent_cli.downloads.models import (
    ActiveJobSnapshot,
    ActiveTorrentRuntime,
    AggregateDownloadStats,
    TorrentIdentity,
)
from torrent_cli.downloads.registry import ActiveDownloadRegistry
from torrent_cli.downloads.settings import DownloadConcurrencySettings
from torrent_cli.engine.handles import TorrentHandleRef
from torrent_cli.models.job import JobStatus


class ConcurrentDownloadManager:
    """Daemon-owned coordinator for active torrent runtimes.

    Admission, identity ownership, capacity, and terminal release are kept in
    this object.  The daemon control thread supplies the persistence and
    libtorrent callbacks; no queue, scheduler, or worker thread is introduced.
    """

    def __init__(self, max_active_downloads: int | DownloadConcurrencySettings = 3) -> None:
        maximum = (
            max_active_downloads.max_active_downloads
            if isinstance(max_active_downloads, DownloadConcurrencySettings)
            else max_active_downloads
        )
        self.registry = ActiveDownloadRegistry(maximum)

    @property
    def max_active_downloads(self) -> int:
        return self.registry.max_active_downloads

    def accept(self, runtime: ActiveTorrentRuntime) -> None:
        self.registry.add(runtime)

    def start(
        self, job_id: str, handle_ref: TorrentHandleRef | None = None
    ) -> ActiveTorrentRuntime:
        """Mark a reserved runtime as started and attach its opaque handle.

        Validation and libtorrent construction are supplied by the daemon
        control loop; this coordinator owns the resulting runtime registration
        and enforces handle uniqueness.
        """

        runtime = self.registry.get(job_id)
        if runtime is None:
            raise KeyError(job_id)
        if runtime.phase is JobStatus.CREATED:
            runtime.phase = JobStatus.VALIDATING
        if handle_ref is not None:
            self.registry.set_handle(job_id, handle_ref)
        return runtime

    def update(self, job_id: str, snapshot: ActiveJobSnapshot) -> ActiveTorrentRuntime:
        """Publish one immutable runtime snapshot for IPC/persistence consumers."""

        runtime = self.registry.get(job_id)
        if runtime is None:
            raise KeyError(job_id)
        runtime.snapshot = snapshot
        return runtime

    def get(self, job_id: str) -> ActiveTorrentRuntime | None:
        return self.registry.get(job_id)

    def remove(self, job_id: str) -> ActiveTorrentRuntime | None:
        return self.registry.remove(job_id)

    def release(
        self,
        job_id: str,
        cleanup: Callable[[ActiveTorrentRuntime], bool],
    ) -> bool:
        """Release a terminal runtime only after its handle is cleaned up."""

        runtime = self.get(job_id)
        if runtime is None:
            return True
        if not cleanup(runtime):
            return False
        self.remove(job_id)
        return True

    def finalize(self, job_id: str, cleanup: Callable[[ActiveTorrentRuntime], bool]) -> bool:
        """Finalize a terminal runtime after durable work and handle cleanup."""

        runtime = self.get(job_id)
        if runtime is None:
            return True
        runtime.terminal = True
        return self.release(job_id, cleanup)

    def set_handle(self, job_id: str, handle_ref: TorrentHandleRef | None) -> None:
        self.registry.set_handle(job_id, handle_ref)

    def set_identity(self, job_id: str, identity: TorrentIdentity | None) -> None:
        self.registry.set_identity(job_id, identity)

    def all(self) -> tuple[ActiveTorrentRuntime, ...]:
        return self.registry.all()

    def tick(self, process_runtime: Callable[[ActiveTorrentRuntime], None]) -> None:
        """Run one control-thread update for every still-registered runtime."""

        for runtime in self.all():
            # A preceding runtime callback may finalize/remove another entry;
            # never process an object that has already left the registry.
            if self.get(runtime.job_id) is runtime:
                process_runtime(runtime)

    def count(self) -> int:
        return self.registry.count()

    def duplicate_owner(self, identity: TorrentIdentity | None) -> str | None:
        return self.registry.find_identity(identity)

    @staticmethod
    def aggregate(snapshots: tuple[ActiveJobSnapshot, ...]) -> AggregateDownloadStats:
        return AggregateDownloadStats(
            active_count=len(snapshots),
            total_download_rate_bps=sum(item.download_rate_bps for item in snapshots),
            total_upload_rate_bps=sum(item.upload_rate_bps for item in snapshots),
            total_peers=sum(item.peer_count for item in snapshots),
            total_seeds=sum(item.seed_count for item in snapshots),
        )
