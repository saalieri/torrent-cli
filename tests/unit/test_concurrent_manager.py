from pathlib import Path

import pytest

from torrent_cli.downloads import (
    ActiveDownloadRegistry,
    ActiveTorrentRuntime,
    ConcurrentDownloadManager,
    TorrentIdentity,
)
from torrent_cli.downloads.models import ActiveJobSnapshot
from torrent_cli.engine.handles import TorrentHandleRef
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.models.job import JobStatus
from torrent_cli.models.progress import DownloadProgress, TorrentState
from torrent_cli.models.source import TorrentSourceType


def runtime(job_id: str, identity: TorrentIdentity | None = None) -> ActiveTorrentRuntime:
    return ActiveTorrentRuntime(
        job_id=job_id,
        source_value="fixture.torrent",
        source_type=TorrentSourceType.FILE,
        output_path=Path("downloads"),
        settings=TorrentSettings(),
        identity=identity,
    )


def test_registry_capacity_and_identity_indexes() -> None:
    registry = ActiveDownloadRegistry(2)
    first = runtime("a", TorrentIdentity("a" * 40))
    second = runtime("b", TorrentIdentity(None, "b" * 64))
    registry.add(first)
    registry.add(second)
    assert registry.count() == 2
    assert registry.find_identity(TorrentIdentity("a" * 40)) == "a"
    with pytest.raises(ValueError, match="capacity"):
        registry.add(runtime("c"))
    registry.remove("a")
    assert registry.find_identity(TorrentIdentity("a" * 40)) is None


def test_hybrid_identity_rejects_matching_either_hash() -> None:
    registry = ActiveDownloadRegistry(3)
    registry.add(runtime("a", TorrentIdentity("a" * 40, "b" * 64)))
    assert registry.find_identity(TorrentIdentity("a" * 40)) == "a"
    assert registry.find_identity(TorrentIdentity(None, "b" * 64)) == "a"
    with pytest.raises(ValueError, match="already active"):
        registry.add(runtime("b", TorrentIdentity("a" * 40, None)))


def test_clearing_identity_removes_both_indexes() -> None:
    registry = ActiveDownloadRegistry(2)
    registry.add(runtime("a", TorrentIdentity("a" * 40, "b" * 64)))
    registry.set_identity("a", None)
    assert registry.find_identity(TorrentIdentity("a" * 40)) is None
    assert registry.find_identity(TorrentIdentity(None, "b" * 64)) is None
    assert registry.get("a") is not None and registry.get("a").identity is None


def test_manager_aggregates_immutable_snapshots() -> None:
    manager = ConcurrentDownloadManager(3)
    snapshots = (
        ActiveJobSnapshot.from_progress(
            "a",
            "A",
            JobStatus.DOWNLOADING,
            DownloadProgress(0.5, 50, 100, 10, 2, 3, 1, 3, TorrentState.DOWNLOADING),
            1,
        ),
        ActiveJobSnapshot.from_progress(
            "b",
            "B",
            JobStatus.DOWNLOADING,
            DownloadProgress(0.2, 20, 100, 20, 4, 5, 2, 5, TorrentState.DOWNLOADING),
            2,
        ),
    )
    aggregate = manager.aggregate(snapshots)
    assert aggregate.active_count == 2
    assert aggregate.total_download_rate_bps == 30
    assert aggregate.total_upload_rate_bps == 6
    assert aggregate.total_peers == 8
    assert aggregate.total_seeds == 3


def test_manager_releases_only_after_cleanup() -> None:
    manager = ConcurrentDownloadManager(1)
    active = runtime("a")
    manager.accept(active)
    manager.set_handle("a", None)
    assert not manager.release("a", lambda _runtime: False)
    assert manager.count() == 1
    assert manager.release("a", lambda _runtime: True)
    assert manager.count() == 0


def test_manager_lifecycle_start_update_and_finalize() -> None:
    manager = ConcurrentDownloadManager(1)
    active = runtime("a")
    manager.accept(active)
    ref = TorrentHandleRef("h")
    assert manager.start("a", ref).handle_ref == ref
    snapshot = ActiveJobSnapshot.from_progress(
        "a",
        "fixture",
        JobStatus.DOWNLOADING,
        DownloadProgress(0.0, 0, 10, 0, 0, 0, 0, 0, TorrentState.DOWNLOADING),
        1,
    )
    assert manager.update("a", snapshot).snapshot == snapshot
    assert manager.finalize("a", lambda item: item.handle_ref == ref)
    assert manager.count() == 0


def test_manager_tick_skips_runtime_removed_by_callback() -> None:
    manager = ConcurrentDownloadManager(2)
    manager.accept(runtime("a"))
    manager.accept(runtime("b"))
    visited: list[str] = []

    def process(item: ActiveTorrentRuntime) -> None:
        visited.append(item.job_id)
        if item.job_id == "a":
            manager.remove("b")

    manager.tick(process)
    assert visited == ["a"]


def test_manager_missing_runtime_operations_are_safe_or_explicit() -> None:
    manager = ConcurrentDownloadManager(1)
    assert manager.remove("missing") is None
    assert manager.release("missing", lambda _runtime: True)
    assert manager.finalize("missing", lambda _runtime: True)
    with pytest.raises(KeyError):
        manager.start("missing")
    with pytest.raises(KeyError):
        manager.update(
            "missing",
            ActiveJobSnapshot.from_progress(
                "missing",
                None,
                JobStatus.DOWNLOADING,
                DownloadProgress(0.0, 0, 0, 0, 0, 0, 0, 0, TorrentState.DOWNLOADING),
                1,
            ),
        )
