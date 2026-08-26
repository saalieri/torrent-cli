from __future__ import annotations

from contextlib import suppress
from io import StringIO
from pathlib import Path

import libtorrent as lt
import pytest
from rich.console import Console

from torrent_cli.config import configure_logging
from torrent_cli.engine.client import metadata_from_info
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.exceptions.storage import StorageError
from torrent_cli.exceptions.torrent import (
    ConfigurationError,
    InsufficientDiskSpaceError,
    InvalidMagnetError,
    InvalidTorrentError,
    MetadataUnavailableError,
    OutputDirectoryError,
    TorrentCliError,
    TorrentEngineError,
)
from torrent_cli.models.events import EngineEvent, EngineEventType, EventSeverity
from torrent_cli.models.job import JobErrorCode
from torrent_cli.models.progress import DownloadProgress, TorrentState
from torrent_cli.services.download import DownloadService, error_code_for
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.ui.console import ConsoleUi
from torrent_cli.utils.job_sources import prepare_job_submission


class FakeEngine:
    def __init__(self, metadata, loops: int = 0) -> None:
        self.metadata = metadata
        self.loops = loops
        self.started = False
        self.shutdown_called = False
        self.polls = 0

    def start(self, source, output, metadata_only=False) -> None:
        self.started = True

    def get_metadata(self):
        return self.metadata

    def process_alerts(self):
        return []

    def get_progress(self):
        return DownloadProgress(
            progress=min(self.polls / max(self.loops, 1), 1.0),
            downloaded_bytes=min(self.polls, self.metadata.total_size),
            total_bytes=self.metadata.total_size,
            download_rate=100,
            upload_rate=0,
            peers=1,
            seeds=0,
            connections=1,
            state=TorrentState.DOWNLOADING,
        )

    def is_complete(self):
        self.polls += 1
        return self.polls > self.loops

    def enable_payload_download(self) -> None:
        pass

    def shutdown(self) -> None:
        self.shutdown_called = True


class InterruptingEngine(FakeEngine):
    def process_alerts(self):
        raise KeyboardInterrupt


class MagnetEngine(FakeEngine):
    def __init__(self, metadata, metadata_after: int = 1, alerts=None) -> None:
        super().__init__(metadata, loops=1)
        self.metadata_after = metadata_after
        self.metadata_calls = 0
        self.alerts = list(alerts or [])

    def get_metadata(self):
        self.metadata_calls += 1
        return self.metadata if self.metadata_calls > self.metadata_after else None

    def get_progress(self):
        if self.get_metadata() is None:
            return DownloadProgress(
                progress=0.0,
                downloaded_bytes=0,
                total_bytes=0,
                download_rate=0,
                upload_rate=0,
                peers=0,
                seeds=0,
                connections=0,
                state=TorrentState.FETCHING_METADATA,
            )
        return super().get_progress()

    def process_alerts(self):
        return self.alerts.pop(0) if self.alerts else []


def test_error_codes_are_stable() -> None:
    cases = [
        (InvalidTorrentError(), JobErrorCode.INVALID_TORRENT),
        (InvalidMagnetError(), JobErrorCode.INVALID_MAGNET),
        (OutputDirectoryError(), JobErrorCode.OUTPUT_DIRECTORY_ERROR),
        (InsufficientDiskSpaceError(1, 0), JobErrorCode.INSUFFICIENT_DISK_SPACE),
        (MetadataUnavailableError(), JobErrorCode.METADATA_TIMEOUT),
        (TorrentEngineError(), JobErrorCode.TORRENT_ENGINE_ERROR),
        (StorageError(), JobErrorCode.DATABASE_ERROR),
        (ConfigurationError(), JobErrorCode.UNKNOWN_ERROR),
        (TorrentCliError(), JobErrorCode.UNKNOWN_ERROR),
        (ValueError(), JobErrorCode.UNKNOWN_ERROR),
    ]
    for error, expected in cases:
        assert error_code_for(error) is expected


def test_fatal_event_mapping_and_tracker_event_redaction(tmp_path: Path) -> None:
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    try:
        service = DownloadService(database)
        job = service.job_service.create(
            prepare_job_submission("magnet:?xt=urn:btih:abc", tmp_path / "out")
        )
        event = EngineEvent.now(
            EngineEventType.TRACKER_WARNING,
            EventSeverity.WARNING,
            "tracker http://user:secret@example.test/key",
        )
        service._record_engine_events(job.id, [event])
        stored = service.events.list_for_job(job.id)[-1]
        assert "secret" not in (stored.message or "")
        fatal = EngineEvent.now(
            EngineEventType.METADATA_FAILED, EventSeverity.FATAL, "metadata failed"
        )
        with pytest.raises(MetadataUnavailableError):
            service._raise_fatal([fatal], metadata_phase=True)
    finally:
        database.dispose()


def test_tracker_warning_is_redacted_in_debug_log(tmp_path: Path) -> None:
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    log_path = tmp_path / "logs" / "torrent.log"
    try:
        logger = configure_logging(debug=True, log_path=log_path)
        service = DownloadService(database, logger=logger)
        job = service.job_service.create(
            prepare_job_submission("magnet:?xt=urn:btih:abc", tmp_path / "out")
        )
        event = EngineEvent.now(
            EngineEventType.TRACKER_WARNING,
            EventSeverity.WARNING,
            "tracker https://user:secret@example.test/private failed",
        )
        service._record_engine_events(job.id, [event])
        log_text = log_path.read_text(encoding="utf-8")
        assert "secret" not in log_text
        assert "magnet:?" not in log_text
    finally:
        database.dispose()


def test_progress_snapshots_are_throttled(tiny_torrent: tuple[Path, bytes], tmp_path: Path) -> None:
    torrent_path, _ = tiny_torrent
    import libtorrent as lt

    metadata = metadata_from_info(lt.load_torrent_file(str(torrent_path)).ti)
    fake_clock = [0.0]
    engine = FakeEngine(metadata, loops=60)
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    try:
        service = DownloadService(
            database,
            engine_factory=lambda settings, logger: engine,
            monotonic=lambda: fake_clock[0],
            sleep=lambda seconds: fake_clock.__setitem__(0, fake_clock[0] + 0.5),
        )
        persisted = []
        original = service.lifecycle.progress
        service.lifecycle.progress = lambda job, progress: (
            persisted.append(progress) or original(job, progress)
        )
        service.execute(str(torrent_path), tmp_path / "out", TorrentSettings())
        assert 9 <= len(persisted) <= 11
        assert engine.shutdown_called
    finally:
        database.dispose()


def test_invalid_source_job_is_failed_before_engine_creation(tmp_path: Path) -> None:
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    created = []

    def factory(settings, logger):
        created.append(True)
        raise AssertionError("engine must not start for an invalid source")

    try:
        service = DownloadService(database, engine_factory=factory)
        with suppress(Exception):
            service.execute("not-a-torrent", tmp_path / "out", TorrentSettings())
        jobs = JobRepository(database).list(limit=1)
        assert not created
        assert jobs[0].status.value == "failed"
        assert jobs[0].error_code == "INVALID_TORRENT"
    finally:
        database.dispose()


def test_output_directory_failure_is_persisted(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path
) -> None:
    torrent_path, _ = tiny_torrent
    output_file = tmp_path / "output-file"
    output_file.write_text("occupied", encoding="utf-8")
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    try:
        service = DownloadService(
            database,
            engine_factory=lambda settings, logger: (_ for _ in ()).throw(
                AssertionError("engine should not start")
            ),
        )
        with pytest.raises(OutputDirectoryError):
            service.execute(str(torrent_path), output_file, TorrentSettings())
        job = JobRepository(database).list(limit=1)[0]
        assert job.error_code is JobErrorCode.OUTPUT_DIRECTORY_ERROR
    finally:
        database.dispose()


def test_disk_space_failure_is_persisted(tiny_torrent: tuple[Path, bytes], tmp_path: Path) -> None:
    torrent_path, _ = tiny_torrent
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    try:

        def factory(settings, logger):
            raise InsufficientDiskSpaceError(100, 1)

        service = DownloadService(database, engine_factory=factory)
        with pytest.raises(InsufficientDiskSpaceError):
            service.execute(str(torrent_path), tmp_path / "out", TorrentSettings())
        job = JobRepository(database).list(limit=1)[0]
        assert job.error_code is JobErrorCode.INSUFFICIENT_DISK_SPACE
    finally:
        database.dispose()


def test_keyboard_interrupt_persists_interrupted_state(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path
) -> None:
    torrent_path, _ = tiny_torrent
    import libtorrent as lt

    metadata = metadata_from_info(lt.load_torrent_file(str(torrent_path)).ti)
    engine = InterruptingEngine(metadata, loops=1)
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    try:
        output = StringIO()
        view = ConsoleUi(Console(file=output, force_terminal=False))
        service = DownloadService(database, engine_factory=lambda settings, logger: engine)
        with suppress(KeyboardInterrupt):
            service.execute(str(torrent_path), tmp_path / "out", TorrentSettings(), ui=view)
        job = JobRepository(database).list(limit=1)[0]
        assert job.status.value == "interrupted"
        assert engine.shutdown_called
        assert f"Job ID       {job.id}" in output.getvalue()
    finally:
        database.dispose()


def test_persistence_failure_attempts_database_error_transition(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path
) -> None:
    torrent_path, _ = tiny_torrent
    metadata = metadata_from_info(lt.load_torrent_file(str(torrent_path)).ti)
    engine = FakeEngine(metadata, loops=20)
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    fake_clock = [0.0]
    try:
        service = DownloadService(
            database,
            engine_factory=lambda settings, logger: engine,
            monotonic=lambda: fake_clock[0],
            sleep=lambda seconds: fake_clock.__setitem__(0, fake_clock[0] + 3.0),
        )

        def fail_snapshot(job, progress):
            raise StorageError("database is locked")

        service.lifecycle.progress = fail_snapshot
        with pytest.raises(StorageError):
            service.execute(str(torrent_path), tmp_path / "out", TorrentSettings())
        job = JobRepository(database).list(limit=1)[0]
        assert job.status.value == "failed"
        assert job.error_code is JobErrorCode.DATABASE_ERROR
        assert engine.shutdown_called
    finally:
        database.dispose()


def test_permanent_persistence_failure_still_stops_engine(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path
) -> None:
    torrent_path, _ = tiny_torrent
    import libtorrent as lt

    metadata = metadata_from_info(lt.load_torrent_file(str(torrent_path)).ti)
    engine = FakeEngine(metadata, loops=20)
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    fake_clock = [0.0]
    try:
        service = DownloadService(
            database,
            engine_factory=lambda settings, logger: engine,
            monotonic=lambda: fake_clock[0],
            sleep=lambda seconds: fake_clock.__setitem__(0, fake_clock[0] + 3.0),
        )
        service.lifecycle.progress = lambda job, progress: (_ for _ in ()).throw(
            StorageError("database is permanently locked")
        )
        service.lifecycle.fail = lambda *args, **kwargs: (_ for _ in ()).throw(
            StorageError("database is permanently locked")
        )
        with pytest.raises(StorageError):
            service.execute(str(torrent_path), tmp_path / "out", TorrentSettings())
        assert engine.shutdown_called
        assert JobRepository(database).list(limit=1)[0].status.value == "downloading"
    finally:
        database.dispose()


def test_magnet_metadata_lifecycle_and_tracker_warning(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path
) -> None:
    torrent_path, _ = tiny_torrent
    metadata = metadata_from_info(lt.load_torrent_file(str(torrent_path)).ti)
    tracker = EngineEvent.now(
        EngineEventType.TRACKER_WARNING,
        EventSeverity.WARNING,
        "tracker https://user:secret@example.test/private failed",
    )
    engine = MagnetEngine(metadata, metadata_after=1, alerts=[[tracker]])
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    fake_clock = [0.0]
    try:
        output = StringIO()
        view = ConsoleUi(Console(file=output, force_terminal=False))
        service = DownloadService(
            database,
            engine_factory=lambda settings, logger: engine,
            monotonic=lambda: fake_clock[0],
            sleep=lambda seconds: fake_clock.__setitem__(0, fake_clock[0] + 1.0),
        )
        result = service.execute(
            "magnet:?xt=urn:btih:0123456789012345678901234567890123456789",
            tmp_path / "out",
            TorrentSettings(),
            ui=view,
        )
        job = JobRepository(database).get(result.job_id)
        assert job is not None
        assert job.status.value == "completed"
        assert job.name == metadata.name
        event_types = [event.event_type.value for event in service.events.list_for_job(job.id)]
        assert event_types == [
            "JOB_CREATED",
            "VALIDATION_STARTED",
            "METADATA_FETCH_STARTED",
            "TRACKER_WARNING",
            "METADATA_RECEIVED",
            "DOWNLOAD_STARTED",
            "DOWNLOAD_COMPLETED",
        ]
        assert all(
            "secret" not in (event.message or "") for event in service.events.list_for_job(job.id)
        )
        assert "magnet:?" not in output.getvalue()
    finally:
        database.dispose()


def test_magnet_metadata_timeout_is_persisted(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path
) -> None:
    torrent_path, _ = tiny_torrent
    metadata = metadata_from_info(lt.load_torrent_file(str(torrent_path)).ti)
    engine = MagnetEngine(metadata, metadata_after=100)
    database = Database(tmp_path / "db" / "torrent.db")
    database.initialize()
    fake_clock = [0.0]
    try:
        service = DownloadService(
            database,
            engine_factory=lambda settings, logger: engine,
            monotonic=lambda: fake_clock[0],
            sleep=lambda seconds: fake_clock.__setitem__(0, fake_clock[0] + 0.5),
        )
        with pytest.raises(MetadataUnavailableError):
            service.execute(
                "magnet:?xt=urn:btih:0123456789012345678901234567890123456789",
                tmp_path / "out",
                TorrentSettings(metadata_timeout=0.5),
            )
        job = JobRepository(database).list(limit=1)[0]
        assert job.status.value == "failed"
        assert job.error_code is JobErrorCode.METADATA_TIMEOUT
        assert engine.shutdown_called
    finally:
        database.dispose()
