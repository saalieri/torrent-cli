from __future__ import annotations

import time
from pathlib import Path
from uuid import uuid4

import pytest

from torrent_cli.daemon.app import (
    DaemonRuntime,
    DaemonState,
    Inspection,
    torrent_settings,
)
from torrent_cli.daemon.settings import DaemonSettings
from torrent_cli.downloads.models import ActiveTorrentRuntime
from torrent_cli.engine.handles import TorrentHandleRef
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.ipc.errors import ActiveDownloadLimitError, DaemonError
from torrent_cli.ipc.schemas import InspectOperationParams, JobAddParams, TorrentSettingsParams
from torrent_cli.models.job import JobStatus
from torrent_cli.models.progress import DownloadProgress, TorrentState
from torrent_cli.models.source import TorrentSource, TorrentSourceType
from torrent_cli.services.job_lifecycle import JobLifecycleService
from torrent_cli.services.job_service import JobService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.utils.job_sources import prepare_job_submission


def test_runtime_state_and_health_serialization() -> None:
    runtime = DaemonRuntime(settings=DaemonSettings(tick_seconds=0.01))
    ping = runtime._handle("system.ping", {})
    assert ping["status"] == "ok"
    assert ping["state"] == "starting"
    status = runtime._handle("system.status", {})
    assert status["state"] == "starting"
    assert status["engine"] == "unavailable"
    runtime._set_state(DaemonState.RUNNING)
    assert runtime.runtime_state.state is DaemonState.RUNNING
    runtime.request_shutdown()
    assert runtime.runtime_state.state is DaemonState.STOPPING


def test_daemon_rejects_stopping_and_unhealthy_job_commands() -> None:
    runtime = DaemonRuntime()
    runtime.request_shutdown()
    with pytest.raises(DaemonError, match="stopping"):
        runtime._handle("job.add", {})

    runtime = DaemonRuntime()
    runtime._database_healthy = False
    with pytest.raises(DaemonError, match="unhealthy"):
        runtime._handle("job.get", {})

    runtime = DaemonRuntime()
    with pytest.raises(DaemonError, match="unknown IPC command"):
        runtime._handle("system.unknown", {})


def test_retained_inspection_result_is_idempotent_and_expires(monkeypatch) -> None:
    runtime = DaemonRuntime()
    inspection_id = uuid4()
    runtime.inspection_result = Inspection(
        inspection_id=inspection_id,
        source=TorrentSource(TorrentSourceType.MAGNET, "magnet:?xt=urn:btih:test"),
        settings=TorrentSettings(),
        started=0,
        metadata={"name": "fixture"},
        finished_at=0,
    )
    result = runtime._inspect_get(InspectOperationParams(inspection_id=inspection_id))
    assert result["state"] == "complete"
    assert runtime._inspect_cancel(InspectOperationParams(inspection_id=inspection_id)) == {
        "cancelled": False
    }
    monkeypatch.setattr("torrent_cli.daemon.app.time.monotonic", lambda: 61)
    runtime._expire_inspection_result()
    assert runtime.inspection_result is None


def test_sample_progress_is_best_effort() -> None:
    runtime = DaemonRuntime()

    class BrokenEngine:
        def get_progress(self):
            raise RuntimeError("progress unavailable")

    runtime.engine = BrokenEngine()  # type: ignore[assignment]
    assert runtime._sample_progress() is None


def test_torrent_settings_transport() -> None:
    settings = torrent_settings(
        TorrentSettingsParams(
            download_limit=10,
            upload_limit=20,
            connections=8,
            listen_port=7000,
            metadata_timeout=12,
            no_dht=True,
            no_pex=True,
            no_lsd=True,
        )
    )
    assert settings.listen_port_start == 7000
    assert settings.listen_port_end == 7010
    assert settings.download_limit == 10
    assert not settings.enable_dht and not settings.enable_pex and not settings.enable_lsd


def test_metadata_phase_persists_independent_progress_snapshot(tmp_path: Path) -> None:
    database = Database(tmp_path / "state" / "torrent.db")
    database.initialize()
    try:
        jobs = JobRepository(database)
        events = EventRepository(database)
        job_service = JobService(jobs)
        job = job_service.create(prepare_job_submission("magnet:?xt=urn:btih:test", tmp_path))
        runtime = DaemonRuntime(settings=DaemonSettings(progress_snapshot_seconds=3.0))
        runtime.database = database
        runtime.jobs = jobs
        runtime.events = events
        runtime.job_service = job_service
        runtime.lifecycle = JobLifecycleService(jobs, events)

        class MetadataEngine:
            def get_metadata(self, _ref: TorrentHandleRef):
                return None

            def status(self, _ref: TorrentHandleRef) -> DownloadProgress:
                return DownloadProgress(0.0, 0, 0, 12, 3, 4, 2, 4, TorrentState.FETCHING_METADATA)

        runtime.engine = MetadataEngine()  # type: ignore[assignment]
        active = ActiveTorrentRuntime(
            job_id=job.id,
            source_value=job.source_value,
            source_type=job.source_type,
            output_path=job.output_path,
            settings=TorrentSettings(),
            phase=JobStatus.FETCHING_METADATA,
            handle_ref=TorrentHandleRef("metadata"),
            metadata_started=time.monotonic(),
            last_persisted=-10.0,
        )
        runtime.manager.accept(active)
        runtime._tick_runtime(active)
        persisted = jobs.get(job.id)
        assert persisted is not None
        assert persisted.peer_count == 4
        assert persisted.seed_count == 2
        assert persisted.download_rate_bps == 12
    finally:
        database.dispose()


def test_created_job_database_failure_is_terminal(tmp_path: Path) -> None:
    database = Database(tmp_path / "state" / "torrent.db")
    database.initialize()
    try:
        jobs = JobRepository(database)
        events = EventRepository(database)
        job_service = JobService(jobs)
        job = job_service.create(prepare_job_submission("missing.torrent", tmp_path))
        runtime = DaemonRuntime()
        runtime.database = database
        runtime.jobs = jobs
        runtime.events = events
        runtime.job_service = job_service
        runtime.lifecycle = JobLifecycleService(jobs, events)
        runtime.manager.accept(
            ActiveTorrentRuntime(
                job.id,
                job.source_value,
                job.source_type,
                job.output_path,
                TorrentSettings(),
            )
        )
        runtime._database_failure("forced failure")
        persisted = jobs.get(job.id)
        assert persisted is not None
        assert persisted.status is JobStatus.FAILED
        assert persisted.error_code is not None
        assert persisted.error_code.value == "DATABASE_ERROR"
        assert runtime.manager.count() == 0
    finally:
        database.dispose()


def _wire_runtime(database: Database) -> DaemonRuntime:
    jobs = JobRepository(database)
    events = EventRepository(database)
    runtime = DaemonRuntime()
    runtime.database = database
    runtime.jobs = jobs
    runtime.events = events
    runtime.job_service = JobService(jobs)
    runtime.lifecycle = JobLifecycleService(jobs, events)
    return runtime


def _add_params(tmp_path: Path, submission_id: str, source: str = "missing.torrent") -> dict:
    return {
        "submission_id": submission_id,
        "source_type": "torrent_file",
        "source_value": source,
        "output_path": str(tmp_path / submission_id),
    }


def test_admission_reserves_capacity_before_async_validation(tmp_path: Path) -> None:
    database = Database(tmp_path / "state" / "torrent.db")
    database.initialize()
    try:
        runtime = _wire_runtime(database)
        accepted = [
            runtime._add_job(JobAddParams.model_validate(_add_params(tmp_path, str(uuid4()))))
            for _ in range(3)
        ]
        assert len(accepted) == 3
        assert runtime.manager.count() == 3
        with pytest.raises(ActiveDownloadLimitError):
            runtime._add_job(JobAddParams.model_validate(_add_params(tmp_path, str(uuid4()))))
        assert len(runtime.jobs.list(limit=20)) == 3  # type: ignore[union-attr]
    finally:
        database.dispose()


def test_invalid_source_fails_after_durable_acceptance(tmp_path: Path) -> None:
    database = Database(tmp_path / "state" / "torrent.db")
    database.initialize()
    try:
        runtime = _wire_runtime(database)

        class IdleEngine:
            session_listen_port = 6881

            def configure_session_connection_limit(self, _maximum: int) -> None:
                pass

        runtime.engine = IdleEngine()  # type: ignore[assignment]
        result = runtime._add_job(JobAddParams.model_validate(_add_params(tmp_path, str(uuid4()))))
        active = runtime.manager.get(result["job_id"])
        assert active is not None
        runtime._tick_runtime(active)
        failed = runtime.jobs.get(result["job_id"])  # type: ignore[union-attr]
        assert failed is not None
        assert failed.status is JobStatus.FAILED
        assert runtime.manager.count() == 0
    finally:
        database.dispose()


def test_shutdown_interrupts_all_reserved_jobs(tmp_path: Path) -> None:
    database = Database(tmp_path / "state" / "torrent.db")
    database.initialize()
    try:
        runtime = _wire_runtime(database)
        jobs = [
            runtime._add_job(JobAddParams.model_validate(_add_params(tmp_path, str(uuid4()))))
            for _ in range(2)
        ]
        runtime._interrupt_all()
        assert runtime.manager.count() == 0
        assert all(
            runtime.jobs.get(item["job_id"]).status is JobStatus.INTERRUPTED  # type: ignore[union-attr]
            for item in jobs
        )
    finally:
        database.dispose()


def test_reserved_runtime_status_is_presented_as_validating(tmp_path: Path) -> None:
    database = Database(tmp_path / "state" / "torrent.db")
    database.initialize()
    try:
        runtime = _wire_runtime(database)
        result = runtime._add_job(JobAddParams.model_validate(_add_params(tmp_path, str(uuid4()))))
        job = runtime.jobs.get(result["job_id"])  # type: ignore[union-attr]
        assert job is not None
        assert runtime._job_with_runtime(job)["status"] == "validating"
    finally:
        database.dispose()
