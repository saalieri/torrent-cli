from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from torrent_cli.daemon.app import DaemonRuntime
from torrent_cli.daemon.launcher import DaemonLauncher
from torrent_cli.downloads.models import ActiveTorrentRuntime
from torrent_cli.engine.handles import TorrentHandleRef
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.exceptions.storage import StorageError
from torrent_cli.ipc.endpoint import EndpointMetadata
from torrent_cli.ipc.errors import DaemonUnavailableError
from torrent_cli.models.job import JobEventType, JobStatus
from torrent_cli.models.progress import DownloadProgress, TorrentState
from torrent_cli.models.source import TorrentSourceType
from torrent_cli.services.job_lifecycle import JobLifecycleService
from torrent_cli.services.job_service import JobService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.utils.job_sources import prepare_job_submission


def _wired_runtime(tmp_path: Path) -> tuple[DaemonRuntime, Database, str]:
    database = Database(tmp_path / "state" / "torrent.db")
    database.initialize()
    jobs = JobRepository(database)
    events = EventRepository(database)
    service = JobService(jobs)
    job = service.create(prepare_job_submission("missing.torrent", tmp_path / "out"), str(uuid4()))
    runtime = DaemonRuntime()
    runtime.database = database
    runtime.jobs = jobs
    runtime.events = events
    runtime.job_service = service
    runtime.lifecycle = JobLifecycleService(jobs, events)
    return runtime, database, job.id


def test_database_failure_retries_terminal_transition(tmp_path: Path, monkeypatch) -> None:
    runtime, database, job_id = _wired_runtime(tmp_path)
    try:
        active = ActiveTorrentRuntime(
            job_id,
            "missing.torrent",
            TorrentSourceType.FILE,
            tmp_path / "out",
            TorrentSettings(),
        )
        runtime.manager.accept(active)
        original = runtime.lifecycle.fail  # type: ignore[union-attr]
        calls = 0

        def flaky(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise StorageError("temporary lock")
            return original(*args, **kwargs)

        monkeypatch.setattr(runtime.lifecycle, "fail", flaky)
        runtime._database_failure("required write failed")
        job = runtime.jobs.get(job_id)  # type: ignore[union-attr]
        assert job is not None and job.status is JobStatus.FAILED
        assert job.error_code is not None and job.error_code.value == "DATABASE_ERROR"
        assert calls == 2
    finally:
        database.dispose()


def test_completion_reuses_tick_progress_sample(tmp_path: Path) -> None:
    runtime, database, job_id = _wired_runtime(tmp_path)
    try:
        assert runtime.jobs is not None and runtime.lifecycle is not None
        job = runtime.jobs.get(job_id)
        assert job is not None
        job = runtime.lifecycle.transition(
            job, JobStatus.VALIDATING, JobEventType.VALIDATION_STARTED
        )
        job = runtime.lifecycle.transition(
            job, JobStatus.DOWNLOADING, JobEventType.DOWNLOAD_STARTED
        )
        samples = 0

        class CompleteEngine:
            def is_complete(self, _ref: TorrentHandleRef) -> bool:
                raise AssertionError("completion must use the tick sample")

            def status(self, _ref: TorrentHandleRef) -> DownloadProgress:
                nonlocal samples
                samples += 1
                return DownloadProgress(1.0, 4, 4, 9, 2, 1, 1, 1, TorrentState.COMPLETED)

            def remove(self, _ref: TorrentHandleRef) -> None:
                return None

            def configure_session_connection_limit(self, _maximum: int) -> None:
                return None

        runtime.engine = CompleteEngine()  # type: ignore[assignment]
        active = ActiveTorrentRuntime(
            job_id,
            "missing.torrent",
            TorrentSourceType.FILE,
            tmp_path / "out",
            TorrentSettings(),
            phase=JobStatus.DOWNLOADING,
            handle_ref=TorrentHandleRef("complete"),
        )
        runtime.manager.accept(active)
        runtime._tick_runtime(active)
        assert samples == 1
        assert runtime.jobs.get(job_id).status is JobStatus.COMPLETED  # type: ignore[union-attr]
    finally:
        database.dispose()


def test_inspection_cleanup_failure_releases_logical_slot() -> None:
    runtime = DaemonRuntime()
    inspection_id = uuid4()

    class BrokenEngine:
        def remove(self, _ref: TorrentHandleRef) -> None:
            raise RuntimeError("remove failed")

        def configure_session_connection_limit(self, _maximum: int) -> None:
            return None

    from torrent_cli.daemon.app import Inspection
    from torrent_cli.models.source import TorrentSource

    runtime.engine = BrokenEngine()  # type: ignore[assignment]
    runtime.inspection = Inspection(
        inspection_id,
        TorrentSource(TorrentSourceType.MAGNET, "magnet:?xt=urn:btih:test"),
        TorrentSettings(),
        0,
        handle_ref=TorrentHandleRef("inspection"),
        metadata={"name": "fixture"},
        finished_at=1,
    )
    runtime._finish_inspection()
    assert runtime.inspection is None
    assert runtime.inspection_result is not None
    assert runtime.state.value == "stopping"
    assert runtime._engine_healthy is False


def test_unreachable_launcher_status_is_distinct_from_stopped(monkeypatch) -> None:
    endpoint = EndpointMetadata(pid=1, instance_id=uuid4(), port=1234, started_at=1)
    monkeypatch.setattr("torrent_cli.daemon.launcher.read_endpoint", lambda: endpoint)
    launcher = DaemonLauncher()

    def unavailable(*_args, **_kwargs):
        raise DaemonUnavailableError("gone")

    monkeypatch.setattr(launcher.client, "request", unavailable)
    result = launcher.status()
    assert result["state"] == "unreachable"
    assert result["pid"] == 1


def test_stopped_launcher_status_when_endpoint_absent(monkeypatch) -> None:
    monkeypatch.setattr("torrent_cli.daemon.launcher.read_endpoint", lambda: None)
    assert DaemonLauncher().status() == {"state": "stopped"}


def test_root_collision_check_ignores_runtime_without_metadata() -> None:
    runtime = DaemonRuntime()
    active = ActiveTorrentRuntime(
        "job",
        "missing.torrent",
        TorrentSourceType.FILE,
        Path("downloads"),
        TorrentSettings(),
    )
    runtime.manager.accept(active)
    runtime._warn_root_collision(active)


def test_database_failure_releases_active_metadata_inspection() -> None:
    from torrent_cli.daemon.app import Inspection
    from torrent_cli.models.source import TorrentSource

    runtime = DaemonRuntime()
    removed: list[str] = []

    class Engine:
        def remove(self, ref: TorrentHandleRef) -> None:
            removed.append(ref.internal_id)

        def configure_session_connection_limit(self, _maximum: int) -> None:
            return None

    runtime.engine = Engine()  # type: ignore[assignment]
    runtime.inspection = Inspection(
        uuid4(),
        TorrentSource(TorrentSourceType.MAGNET, "magnet:?xt=urn:btih:test"),
        TorrentSettings(),
        0,
        handle_ref=TorrentHandleRef("inspection"),
    )
    runtime._database_failure("database unavailable")
    assert runtime.inspection is None
    assert removed == ["inspection"]
