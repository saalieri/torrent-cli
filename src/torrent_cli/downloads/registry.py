from __future__ import annotations

from collections import OrderedDict

from torrent_cli.downloads.models import ActiveTorrentRuntime, TorrentIdentity
from torrent_cli.engine.handles import TorrentHandleRef


class ActiveDownloadRegistry:
    """Ordered, daemon-thread-owned registry of active torrent runtimes."""

    def __init__(self, max_active_downloads: int) -> None:
        if not 1 <= max_active_downloads <= 32:
            raise ValueError("max_active_downloads must be between 1 and 32")
        self.max_active_downloads = max_active_downloads
        self._by_job: OrderedDict[str, ActiveTorrentRuntime] = OrderedDict()
        self._by_v1: dict[str, str] = {}
        self._by_v2: dict[str, str] = {}

    def add(self, runtime: ActiveTorrentRuntime) -> None:
        if runtime.job_id in self._by_job:
            raise ValueError(f"job {runtime.job_id} is already active")
        if self.count() >= self.max_active_downloads:
            raise ValueError("active download capacity is full")
        self._by_job[runtime.job_id] = runtime
        try:
            self.set_identity(runtime.job_id, runtime.identity)
        except Exception:
            self._by_job.pop(runtime.job_id, None)
            raise
        self._assert_invariants()

    def set_identity(self, job_id: str, identity: TorrentIdentity | None) -> None:
        runtime = self._by_job.get(job_id)
        if runtime is None:
            raise KeyError(job_id)
        if identity is None:
            # Clear the old indexes as well as the runtime field.  Leaving an
            # index entry behind makes a subsequently submitted equivalent
            # torrent appear active after the runtime has lost its identity.
            self._remove_identity(job_id)
            runtime.identity = None
            self._assert_invariants()
            return
        for value, index in (
            (identity.info_hash_v1, self._by_v1),
            (identity.info_hash_v2, self._by_v2),
        ):
            if value is None:
                continue
            owner = index.get(value)
            if owner is not None and owner != job_id:
                raise ValueError("torrent identity is already active")
        self._remove_identity(job_id)
        runtime.identity = identity
        if identity.info_hash_v1:
            self._by_v1[identity.info_hash_v1] = job_id
        if identity.info_hash_v2:
            self._by_v2[identity.info_hash_v2] = job_id
        self._assert_invariants()

    def set_handle(self, job_id: str, handle_ref: TorrentHandleRef | None) -> None:
        """Attach a unique engine handle to a reserved runtime."""

        runtime = self._by_job.get(job_id)
        if runtime is None:
            raise KeyError(job_id)
        if handle_ref is not None:
            for other_job, other in self._by_job.items():
                if other_job != job_id and other.handle_ref == handle_ref:
                    raise ValueError("torrent handle is already owned by another job")
        runtime.handle_ref = handle_ref
        self._assert_invariants()

    def find_identity(self, identity: TorrentIdentity | None) -> str | None:
        if identity is None:
            return None
        for value, index in (
            (identity.info_hash_v1, self._by_v1),
            (identity.info_hash_v2, self._by_v2),
        ):
            if value and value in index:
                return index[value]
        return None

    def get(self, job_id: str) -> ActiveTorrentRuntime | None:
        return self._by_job.get(job_id)

    def remove(self, job_id: str) -> ActiveTorrentRuntime | None:
        runtime = self._by_job.pop(job_id, None)
        if runtime is not None:
            self._remove_identity(job_id)
            self._assert_invariants()
        return runtime

    def all(self) -> tuple[ActiveTorrentRuntime, ...]:
        return tuple(self._by_job.values())

    def count(self) -> int:
        return len(self._by_job)

    def _remove_identity(self, job_id: str) -> None:
        for index in (self._by_v1, self._by_v2):
            for value, owner in list(index.items()):
                if owner == job_id:
                    del index[value]

    def _assert_invariants(self) -> None:
        if self.count() > self.max_active_downloads:
            raise AssertionError("active registry exceeds configured capacity")
        if len(set(self._by_job)) != self.count():
            raise AssertionError("active job IDs are not unique")
        for value, job_id in (*self._by_v1.items(), *self._by_v2.items()):
            if job_id not in self._by_job:
                raise AssertionError(f"identity {value} points to a missing runtime")
        handles = [
            runtime.handle_ref.internal_id
            for runtime in self._by_job.values()
            if runtime.handle_ref is not None
        ]
        if len(handles) != len(set(handles)):
            raise AssertionError("torrent handles are not unique")
