from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from torrent_cli.engine.alerts import redact_sensitive
from torrent_cli.engine.client import TorrentEngine
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.engine.source import parse_torrent_source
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
from torrent_cli.models.events import EngineEvent, EngineEventType
from torrent_cli.models.job import DownloadJob, JobErrorCode, JobEventType, JobStatus
from torrent_cli.models.progress import DownloadProgress
from torrent_cli.models.source import TorrentSourceType
from torrent_cli.services.job_lifecycle import JobLifecycleService
from torrent_cli.services.job_service import JobService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.ui.console import ConsoleUi
from torrent_cli.utils.job_sources import prepare_job_submission
from torrent_cli.utils.paths import resolve_output_directory

EngineFactory = Callable[[TorrentSettings, logging.Logger], TorrentEngine]


@dataclass(frozen=True)
class DownloadResult:
    job_id: str
    job: DownloadJob


def error_code_for(error: BaseException) -> JobErrorCode:
    if isinstance(error, InvalidTorrentError):
        return JobErrorCode.INVALID_TORRENT
    if isinstance(error, InvalidMagnetError):
        return JobErrorCode.INVALID_MAGNET
    if isinstance(error, OutputDirectoryError):
        return JobErrorCode.OUTPUT_DIRECTORY_ERROR
    if isinstance(error, InsufficientDiskSpaceError):
        return JobErrorCode.INSUFFICIENT_DISK_SPACE
    if isinstance(error, MetadataUnavailableError):
        return JobErrorCode.METADATA_TIMEOUT
    if isinstance(error, TorrentEngineError):
        return JobErrorCode.TORRENT_ENGINE_ERROR
    if isinstance(error, StorageError):
        return JobErrorCode.DATABASE_ERROR
    if isinstance(error, ConfigurationError):
        return JobErrorCode.UNKNOWN_ERROR
    if isinstance(error, TorrentCliError):
        return JobErrorCode.UNKNOWN_ERROR
    return JobErrorCode.UNKNOWN_ERROR


class DownloadService:
    """Coordinates one foreground torrent run and its durable job state."""

    def __init__(
        self,
        database: Database,
        *,
        engine_factory: EngineFactory = TorrentEngine,
        logger: logging.Logger | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.database = database
        self.engine_factory = engine_factory
        self.logger = logger or logging.getLogger("torrent_cli")
        self.monotonic = monotonic
        self.sleep = sleep
        self.jobs = JobRepository(database)
        self.events = EventRepository(database)
        self.job_service = JobService(self.jobs)
        self.lifecycle = JobLifecycleService(self.jobs, self.events, self.logger)

    def execute(
        self,
        source_value: str,
        output: Path,
        settings: TorrentSettings,
        *,
        debug: bool = False,
        ui: ConsoleUi | None = None,
    ) -> DownloadResult:
        del debug  # logging is configured by the command boundary
        submission = prepare_job_submission(source_value, output)
        job = self.job_service.create(submission)
        view = ui or ConsoleUi()
        view.job_created(job.id)
        source_label = (
            "Magnet URI"
            if submission.source_type is TorrentSourceType.MAGNET
            else submission.source_value
        )
        source_kind = (
            "Magnet" if submission.source_type is TorrentSourceType.MAGNET else "Torrent File"
        )
        view.startup(source_label, source_kind, str(submission.output_path))
        engine: TorrentEngine | None = None
        last_persisted = self.monotonic()
        try:
            job = self.lifecycle.transition(
                job, JobStatus.VALIDATING, JobEventType.VALIDATION_STARTED, "Validation started"
            )
            source = parse_torrent_source(submission.source_value)
            output_directory = resolve_output_directory(submission.output_path)
            engine = self.engine_factory(settings, self.logger)
            if source.type is TorrentSourceType.MAGNET:
                job = self.lifecycle.transition(
                    job,
                    JobStatus.FETCHING_METADATA,
                    JobEventType.METADATA_FETCH_STARTED,
                    "Fetching torrent metadata",
                )
            engine.start(source, output_directory)
            metadata = engine.get_metadata()
            started = self.monotonic()
            if source.type is TorrentSourceType.MAGNET:
                while metadata is None:
                    events = engine.process_alerts()
                    self._record_engine_events(job.id, events)
                    self._raise_fatal(events, metadata_phase=True)
                    elapsed = self.monotonic() - started
                    if elapsed >= settings.metadata_timeout:
                        raise MetadataUnavailableError(
                            "torrent metadata was not discovered before the configured timeout"
                        )
                    view.metadata_waiting(elapsed, engine.get_progress())
                    self.sleep(settings.poll_interval)
                    metadata = engine.get_metadata()
                job = self.lifecycle.metadata(job, metadata)
                view.stop_live()
                view.metadata(metadata)
                engine.enable_payload_download()
                job = self.lifecycle.transition(
                    job, JobStatus.DOWNLOADING, JobEventType.DOWNLOAD_STARTED, "Download started"
                )
            else:
                if metadata is not None:
                    job = self.lifecycle.metadata(job, metadata)
                    view.metadata(metadata)
                job = self.lifecycle.transition(
                    job, JobStatus.DOWNLOADING, JobEventType.DOWNLOAD_STARTED, "Download started"
                )

            while not engine.is_complete():
                events = engine.process_alerts()
                self._record_engine_events(job.id, events)
                self._raise_fatal(events)
                progress = engine.get_progress()
                view.download(progress)
                now = self.monotonic()
                if now - last_persisted >= 3.0:
                    job = self.lifecycle.progress(job, progress)
                    last_persisted = now
                self.sleep(settings.poll_interval)
            final_progress = engine.get_progress()
            job = self.lifecycle.complete(job, final_progress)
            view.completed(job.id, job, final_progress, str(output_directory))
            return DownloadResult(job.id, job)
        except KeyboardInterrupt:
            self._interrupt(job, engine, view)
            raise
        except Exception as error:
            if isinstance(error, StorageError):
                self._handle_persistence_failure(job, engine, error)
            else:
                try:
                    current = self.jobs.get(job.id) or job
                    self.lifecycle.fail(
                        current,
                        error_code_for(error),
                        self._safe_error_message(error),
                        self._progress(engine),
                    )
                except StorageError as persistence_error:
                    self._handle_persistence_failure(job, engine, persistence_error)
                    raise persistence_error from error
            raise
        finally:
            view.stop_live()
            if engine is not None:
                engine.shutdown()

    def _interrupt(self, job: DownloadJob, engine: TorrentEngine | None, view: ConsoleUi) -> None:
        progress: DownloadProgress | None = None
        try:
            progress = self._progress(engine)
            current = self.jobs.get(job.id) or job
            if current.status in {
                JobStatus.VALIDATING,
                JobStatus.FETCHING_METADATA,
                JobStatus.DOWNLOADING,
            }:
                self.lifecycle.interrupt(current, progress)
        except StorageError as error:
            self.logger.error(
                "unable to persist interruption for job %s: %s",
                job.id,
                redact_sensitive(str(error)),
            )
        finally:
            view.interrupted(job.id, progress)

    def _handle_persistence_failure(
        self, job: DownloadJob, engine: TorrentEngine | None, error: StorageError
    ) -> None:
        """Try once to leave an explicit durable failure when persistence recovers."""

        sanitized = self._safe_error_message(error)
        self.logger.error("job %s persistence failure: %s", job.id, sanitized)
        try:
            current = self.jobs.get(job.id) or job
            if current.status in {
                JobStatus.VALIDATING,
                JobStatus.FETCHING_METADATA,
                JobStatus.DOWNLOADING,
            }:
                self.lifecycle.fail(
                    current,
                    JobErrorCode.DATABASE_ERROR,
                    f"database persistence failed: {sanitized}",
                    self._progress(engine),
                )
        except StorageError as terminal_error:
            self.logger.error(
                "unable to persist database failure for job %s: %s",
                job.id,
                redact_sensitive(str(terminal_error)),
            )

    @staticmethod
    def _safe_error_message(error: BaseException) -> str:
        message = redact_sensitive(str(error)).strip() or error.__class__.__name__
        return message[:500]

    @staticmethod
    def _progress(engine: TorrentEngine | None) -> DownloadProgress | None:
        return engine.get_progress() if engine is not None else None

    def _record_engine_events(self, job_id: str, events: list[EngineEvent]) -> None:
        for event in events:
            if event.kind in {EngineEventType.TRACKER_WARNING, EngineEventType.TRACKER_ERROR}:
                self.lifecycle.add_event(
                    job_id,
                    JobEventType.TRACKER_WARNING,
                    redact_sensitive(event.message),
                    {"severity": event.severity.value, "recoverable": True},
                )

    @staticmethod
    def _raise_fatal(events: list[EngineEvent], metadata_phase: bool = False) -> None:
        for event in events:
            if event.severity.value == "fatal":
                if metadata_phase and event.kind in {
                    EngineEventType.TORRENT_ERROR,
                    EngineEventType.METADATA_FAILED,
                }:
                    raise MetadataUnavailableError(event.message)
                raise TorrentEngineError(event.message)
