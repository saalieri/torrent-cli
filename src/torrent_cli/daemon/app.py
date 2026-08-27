from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, Queue
from typing import Any
from uuid import UUID, uuid4

import libtorrent as lt
from pydantic import ValidationError

from torrent_cli import __version__
from torrent_cli.config import (
    configure_daemon_logging,
    get_endpoint_path,
    get_ipc_key_path,
    get_lock_path,
)
from torrent_cli.daemon.settings import DaemonSettings
from torrent_cli.daemon.singleton import SingletonLock
from torrent_cli.engine.alerts import redact_sensitive
from torrent_cli.engine.client import TorrentEngine, metadata_from_info
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.engine.source import parse_torrent_source
from torrent_cli.exceptions.storage import (
    AmbiguousJobIdError,
    JobNotFoundError,
    StorageError,
)
from torrent_cli.exceptions.torrent import (
    InvalidMagnetError,
    InvalidTorrentError,
    MetadataUnavailableError,
    TorrentEngineError,
)
from torrent_cli.ipc.auth import load_or_create_key
from torrent_cli.ipc.endpoint import (
    EndpointMetadata,
    endpoint_now,
    remove_endpoint_if_owned,
    write_endpoint,
)
from torrent_cli.ipc.errors import DaemonBusyError, DaemonError
from torrent_cli.ipc.schemas import (
    EmptyParams,
    InspectOperationParams,
    InspectStartParams,
    IpcErrorResponse,
    IpcResponse,
    JobAddParams,
    JobGetParams,
    JobListParams,
    TorrentSettingsParams,
    validate_command_result,
)
from torrent_cli.ipc.server import DaemonCommand, IpcServer
from torrent_cli.models.daemon import DaemonRuntimeState, DaemonState
from torrent_cli.models.job import JobErrorCode, JobEvent, JobEventType, JobStatus
from torrent_cli.models.progress import DownloadProgress
from torrent_cli.models.source import TorrentSource, TorrentSourceType
from torrent_cli.services.errors import error_code_for
from torrent_cli.services.job_lifecycle import JobLifecycleService
from torrent_cli.services.job_service import JobService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.utils.job_output import job_to_dict
from torrent_cli.utils.job_sources import JobSubmission
from torrent_cli.utils.paths import resolve_output_directory


@dataclass
class ActiveDownload:
    job_id: str
    source_value: str
    source_type: TorrentSourceType
    output_path: Path
    settings: TorrentSettings
    debug: bool = False
    phase: JobStatus = JobStatus.CREATED
    metadata_started: float | None = None
    last_persisted: float = 0.0


@dataclass
class Inspection:
    inspection_id: UUID
    source: TorrentSource
    settings: TorrentSettings
    started: float
    metadata: dict[str, Any] | None = None
    error: str | None = None
    finished_at: float | None = None


def torrent_settings(params: TorrentSettingsParams) -> TorrentSettings:
    return TorrentSettings(
        listen_port_start=params.listen_port,
        listen_port_end=min(params.listen_port + 10, 65535),
        enable_dht=not params.no_dht,
        enable_pex=not params.no_pex,
        enable_lsd=not params.no_lsd,
        max_connections=params.connections,
        download_limit=params.download_limit,
        upload_limit=params.upload_limit,
        metadata_timeout=params.metadata_timeout,
    )


class DaemonRuntime:
    def __init__(self, *, settings: DaemonSettings | None = None) -> None:
        self.settings = settings or DaemonSettings()
        self.logger: logging.Logger = logging.getLogger("torrent_cli.daemon")
        self.database: Database | None = None
        self.jobs: JobRepository | None = None
        self.events: EventRepository | None = None
        self.lifecycle: JobLifecycleService | None = None
        self.job_service: JobService | None = None
        self.engine: TorrentEngine | None = None
        self.ipc: IpcServer | None = None
        self.lock = SingletonLock(get_lock_path())
        self.instance_id = uuid4()
        self.started_at = datetime.now(UTC)
        self.state = DaemonState.STARTING
        self.runtime_state = DaemonRuntimeState(
            state=self.state,
            instance_id=self.instance_id,
            started_at=self.started_at,
            active_job_id=None,
        )
        self.active: ActiveDownload | None = None
        self.inspection: Inspection | None = None
        self.inspection_result: Inspection | None = None
        # The daemon records only the first occurrence of each sanitized
        # tracker warning per job. Repeated alerts remain available in the
        # debug log without creating unbounded event rows or memory growth.
        self._tracker_warning_seen: set[tuple[str, str]] = set()
        self._shutdown = False
        self._closed = False
        self._database_healthy = True
        self._engine_healthy = False
        self._ipc_healthy = False
        self._main_loop_healthy = False

    def initialize(self) -> None:
        self.logger = configure_daemon_logging()
        self.logger.info("daemon startup requested")
        if not self.lock.acquire():
            raise RuntimeError("another torrent daemon is already running")
        self.logger.info("singleton lock acquired")
        try:
            self.database = Database()
            self.database.initialize()
            self.logger.info("database initialized")
            self.jobs = JobRepository(self.database)
            self.events = EventRepository(self.database)
            self.lifecycle = JobLifecycleService(self.jobs, self.events, self.logger)
            self.job_service = JobService(self.jobs)
            self._reconcile_stale_jobs()
            key = load_or_create_key(get_ipc_key_path())
            self.engine = TorrentEngine(TorrentSettings(), self.logger, persistent=True)
            self._engine_healthy = True
            self.logger.info("libtorrent initialized")
            self.ipc = IpcServer(
                Queue(),
                key,
                host=self.settings.host,
                protocol_version=self.settings.protocol_version,
                max_message_bytes=self.settings.max_message_bytes,
                request_timeout=self.settings.request_timeout_seconds,
            )
            _, port = self.ipc.start()
            self._ipc_healthy = True
            self.logger.info("IPC bound port=%s", port)
            self._set_state(DaemonState.RUNNING)
            write_endpoint(
                EndpointMetadata(
                    pid=__import__("os").getpid(),
                    instance_id=self.instance_id,
                    port=port,
                    started_at=endpoint_now(),
                ),
                get_endpoint_path(),
            )
            self.logger.info("daemon ready instance=%s port=%s", self.instance_id, port)
        except Exception:
            self.close()
            raise

    def run(self) -> None:
        if self.ipc is None:
            raise RuntimeError("daemon has not been initialized")
        commands = self.ipc.commands
        self._main_loop_healthy = True
        try:
            while not self._shutdown:
                for _ in range(self.settings.max_commands_per_tick):
                    try:
                        command = commands.get_nowait()
                    except Empty:
                        break
                    self._dispatch(command)
                self._tick()
                time.sleep(self.settings.tick_seconds)
        finally:
            self._main_loop_healthy = False

    def request_shutdown(self) -> None:
        if not self._shutdown:
            self.logger.info("shutdown requested")
        self._shutdown = True
        self._set_state(DaemonState.STOPPING)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._shutdown = True
        self.logger.info("daemon cleanup starting")
        try:
            if self.state in {DaemonState.RUNNING, DaemonState.STOPPING}:
                self._set_state(DaemonState.STOPPING)
                self._interrupt_active()
                self._cancel_inspection()
                self.inspection_result = None
            if self.engine is not None:
                try:
                    self.logger.info("stopping engine")
                    self.engine.shutdown()
                    self.logger.info("engine stopped")
                except Exception:
                    self._engine_healthy = False
                    self.logger.error("engine shutdown failed", exc_info=True)
                finally:
                    self._engine_healthy = False
            if self.ipc is not None:
                try:
                    self.logger.info("stopping IPC")
                    self.ipc.stop()
                    self.logger.info("IPC stopped")
                except Exception:
                    self._ipc_healthy = False
                    self.logger.error("IPC shutdown failed", exc_info=True)
                finally:
                    self._ipc_healthy = False
            try:
                remove_endpoint_if_owned(self.instance_id, get_endpoint_path())
            except Exception:
                self.logger.error("unable to remove daemon endpoint", exc_info=True)
            if self.database is not None:
                try:
                    self.logger.info("closing database")
                    self.database.dispose()
                except Exception:
                    self.logger.error("database shutdown failed", exc_info=True)
        finally:
            self.lock.release()
            self.logger.info("daemon stopped")

    def _set_state(self, state: DaemonState) -> None:
        self.state = state
        self.runtime_state = DaemonRuntimeState(
            state=state,
            instance_id=self.instance_id,
            started_at=self.started_at,
            active_job_id=self.active.job_id if self.active else None,
        )

    def _sync_runtime_state(self) -> None:
        self.runtime_state = DaemonRuntimeState(
            state=self.state,
            instance_id=self.instance_id,
            started_at=self.started_at,
            active_job_id=self.active.job_id if self.active else None,
        )

    def _dispatch(self, command: DaemonCommand) -> None:
        request = command.request
        try:
            result = validate_command_result(
                request.command, self._handle(request.command, request.params)
            )
            response = IpcResponse(
                protocol_version=self.settings.protocol_version,
                request_id=request.request_id,
                ok=True,
                result=result,
            )
        except DaemonError as exc:
            response = self._error(request.request_id, exc.code, exc.message, exc.retryable)
        except ValidationError as exc:
            response = self._error(
                request.request_id, "INVALID_REQUEST", redact_sensitive(str(exc))
            )
        except (InvalidMagnetError, InvalidTorrentError) as exc:
            response = self._error(request.request_id, "INVALID_SOURCE", redact_sensitive(str(exc)))
        except JobNotFoundError as exc:
            response = self._error(request.request_id, "JOB_NOT_FOUND", redact_sensitive(str(exc)))
        except AmbiguousJobIdError as exc:
            response = self._error(request.request_id, "AMBIGUOUS_JOB", redact_sensitive(str(exc)))
        except StorageError as exc:
            self._database_healthy = False
            response = self._error(request.request_id, "DATABASE_ERROR", redact_sensitive(str(exc)))
        except Exception as exc:
            message = redact_sensitive(str(exc))
            self.logger.error(
                "IPC command failed request_id=%s: %s", str(request.request_id)[:8], message
            )
            response = self._error(request.request_id, "INTERNAL_ERROR", message)
        command.response.put(response)

    def _error(
        self, request_id: UUID, code: str, message: str, retryable: bool = False
    ) -> IpcResponse:
        return IpcResponse(
            protocol_version=self.settings.protocol_version,
            request_id=request_id,
            ok=False,
            error=IpcErrorResponse(
                code=code,
                message=redact_sensitive(message[:1000]),
                retryable=retryable,
            ),
        )

    def _handle(self, command: str, params: dict[str, Any]) -> dict[str, Any]:
        if command == "system.ping":
            EmptyParams.model_validate(params)
            return {
                "status": "ok",
                "state": self.state.value,
                "instance_id": str(self.instance_id),
                "daemon_version": __version__,
                "protocol_version": self.settings.protocol_version,
                "pid": __import__("os").getpid(),
            }
        if command == "system.status":
            EmptyParams.model_validate(params)
            self._sync_runtime_state()
            return {
                "state": self.runtime_state.state.value,
                "pid": __import__("os").getpid(),
                "instance_id": str(self.instance_id),
                "uptime_seconds": max(
                    0, int((datetime.now(UTC) - self.started_at).total_seconds())
                ),
                "app_version": __version__,
                "protocol_version": self.settings.protocol_version,
                "active_job_id": self.runtime_state.active_job_id,
                "torrent_state": self.active.phase.value
                if self.active
                else ("fetching_metadata" if self.inspection else None),
                "database": "healthy" if self._database_healthy else "unhealthy",
                "engine": "healthy" if self._engine_healthy else "unavailable",
                "ipc": (
                    "healthy"
                    if self._ipc_healthy
                    and self.ipc is not None
                    and self.ipc.thread is not None
                    and self.ipc.thread.is_alive()
                    else "unavailable"
                ),
                "main_loop": "healthy" if self._main_loop_healthy else "starting",
            }
        if command == "system.shutdown":
            EmptyParams.model_validate(params)
            self.request_shutdown()
            return {"status": "shutdown accepted"}
        if self.state is DaemonState.STOPPING and command in {
            "job.add",
            "metadata.inspect.start",
        }:
            raise DaemonError("DAEMON_STOPPING", "daemon is stopping", retryable=True)
        if not self._database_healthy and command.startswith("job."):
            raise DaemonError("DATABASE_ERROR", "daemon database is unhealthy", retryable=False)
        if command == "job.add":
            return self._add_job(JobAddParams.model_validate(params))
        if command == "job.list":
            list_query = JobListParams.model_validate(params)
            assert self.jobs is not None
            parsed = JobStatus(list_query.status.lower()) if list_query.status else None
            return {"jobs": [job_to_dict(job) for job in self.jobs.list(parsed, list_query.limit)]}
        if command == "job.get":
            get_query = JobGetParams.model_validate(params)
            assert self.jobs is not None and self.events is not None
            job = self.jobs.get_by_identifier(get_query.identifier)
            result: dict[str, Any] = {"job": job_to_dict(job)}
            if get_query.events:
                result["events"] = [
                    {
                        "id": event.id,
                        "job_id": event.job_id,
                        "event_type": event.event_type.value,
                        "from_status": event.from_status.value if event.from_status else None,
                        "to_status": event.to_status.value if event.to_status else None,
                        "message": event.message,
                        "details": event.details,
                        "created_at": event.created_at.isoformat(),
                    }
                    for event in self.events.list_for_job(job.id)
                ]
            return result
        if command == "metadata.inspect.start":
            return self._inspect_start(InspectStartParams.model_validate(params))
        if command == "metadata.inspect.get":
            return self._inspect_get(InspectOperationParams.model_validate(params))
        if command == "metadata.inspect.cancel":
            return self._inspect_cancel(InspectOperationParams.model_validate(params))
        raise DaemonError("UNKNOWN_COMMAND", "unknown IPC command")

    def _add_job(self, query: JobAddParams) -> dict[str, Any]:
        assert self.jobs is not None and self.job_service is not None
        submission_id = str(query.submission_id)
        # Idempotent retries must return the original acceptance even while the
        # single active slot is occupied. Check this before the busy guard.
        existing = self.jobs.get_by_submission_id(submission_id)
        if existing is not None:
            return {"job_id": existing.id, "status": existing.status.value, "accepted": True}
        if self.active is not None or self.inspection is not None:
            raise DaemonBusyError(
                f"The daemon is busy (active job {self.active.job_id})"
                if self.active
                else "The daemon is busy with metadata inspection"
            )
        source_type = (
            TorrentSourceType.MAGNET if query.source_type == "magnet" else TorrentSourceType.FILE
        )
        source_value = query.source_value.strip()
        if source_type is TorrentSourceType.FILE:
            source_value = str(Path(source_value).expanduser().resolve(strict=False))
        output_path = Path(query.output_path).expanduser().resolve(strict=False)
        import hashlib
        import os

        canonical = (
            f"magnet:{source_value}"
            if source_type is TorrentSourceType.MAGNET
            else f"torrent_file:{os.path.normcase(source_value)}"
        )
        submission = JobSubmission(
            source_type,
            source_value,
            hashlib.sha256(canonical.encode()).hexdigest(),
            output_path,
            submission_id,
        )
        job = self.job_service.create(submission, submission_id)
        self.active = ActiveDownload(
            job.id,
            source_value,
            source_type,
            output_path,
            torrent_settings(query.settings),
            query.settings.debug,
        )
        self._sync_runtime_state()
        self.logger.info("job accepted job_id=%s", job.id)
        return {"job_id": job.id, "status": job.status.value, "accepted": True}

    def _tick(self) -> None:
        if self.inspection is not None:
            self._tick_inspection()
        if self.active is not None:
            self._tick_download()
        self._expire_inspection_result()

    def _tick_download(self) -> None:
        assert self.active is not None and self.jobs is not None and self.lifecycle is not None
        active = self.active
        try:
            if active.phase is JobStatus.CREATED:
                job = self.jobs.get(active.job_id)
                if job is None:
                    self.active = None
                    self._sync_runtime_state()
                    return
                job = self.lifecycle.transition(
                    job, JobStatus.VALIDATING, JobEventType.VALIDATION_STARTED, "Validation started"
                )
                active.phase = JobStatus.VALIDATING
                source = parse_torrent_source(active.source_value)
                output = resolve_output_directory(active.output_path)
                assert self.engine is not None
                self._set_debug_logging(active.debug)
                self.engine.apply_settings(active.settings)
                if source.type is TorrentSourceType.MAGNET:
                    job = self.lifecycle.transition(
                        job,
                        JobStatus.FETCHING_METADATA,
                        JobEventType.METADATA_FETCH_STARTED,
                        "Fetching torrent metadata",
                    )
                    active.phase = JobStatus.FETCHING_METADATA
                    active.metadata_started = time.monotonic()
                self.engine.start(source, output)
                if source.type is TorrentSourceType.FILE:
                    metadata = self.engine.get_metadata()
                    if metadata is not None:
                        job = self.lifecycle.metadata(job, metadata)
                    job = self.lifecycle.transition(
                        job,
                        JobStatus.DOWNLOADING,
                        JobEventType.DOWNLOAD_STARTED,
                        "Download started",
                    )
                    self.lifecycle.add_event(
                        job.id,
                        JobEventType.DAEMON_DOWNLOAD_STARTED,
                        "Daemon started torrent payload",
                    )
                    active.phase = JobStatus.DOWNLOADING
                    active.last_persisted = time.monotonic()
                    self.logger.info("job started job_id=%s", active.job_id)
                    self._sync_runtime_state()
                return
            assert self.engine is not None
            events = self.engine.process_alerts()
            for event in events:
                if event.kind.value in {"tracker_warning", "tracker_error"}:
                    sanitized = redact_sensitive(event.message)
                    warning_key = (active.job_id, sanitized)
                    first_occurrence = warning_key not in self._tracker_warning_seen
                    if not first_occurrence:
                        self.logger.debug("tracker warning repeat: %s", sanitized)
                    else:
                        if len(self._tracker_warning_seen) >= 256:
                            self._tracker_warning_seen.pop()
                        self._tracker_warning_seen.add(warning_key)
                        self.logger.warning("tracker warning: %s", sanitized)
                    if self.lifecycle is not None and first_occurrence:
                        # Only the first sanitized occurrence is significant;
                        # repeated warnings are intentionally debug-only.
                        self.lifecycle.add_event(
                            active.job_id,
                            JobEventType.TRACKER_WARNING,
                            sanitized,
                            {"severity": event.severity.value, "recoverable": True},
                        )
                if event.severity.value == "fatal":
                    if active.phase is JobStatus.FETCHING_METADATA:
                        raise MetadataUnavailableError(event.message)
                    raise TorrentEngineError(event.message)
            if active.phase is JobStatus.FETCHING_METADATA:
                metadata = self.engine.get_metadata()
                if metadata is not None:
                    job = self.jobs.get(active.job_id)
                    if job is not None:
                        job = self.lifecycle.metadata(job, metadata)
                        self.engine.enable_payload_download()
                        job = self.lifecycle.transition(
                            job,
                            JobStatus.DOWNLOADING,
                            JobEventType.DOWNLOAD_STARTED,
                            "Download started",
                        )
                        self.lifecycle.add_event(
                            job.id,
                            JobEventType.DAEMON_DOWNLOAD_STARTED,
                            "Daemon started torrent payload",
                        )
                        active.phase = JobStatus.DOWNLOADING
                        active.last_persisted = time.monotonic()
                        self.logger.info("job started job_id=%s", active.job_id)
                        self._sync_runtime_state()
                elif (
                    active.metadata_started is not None
                    and time.monotonic() - active.metadata_started
                    >= active.settings.metadata_timeout
                ):
                    raise MetadataUnavailableError(
                        "torrent metadata was not discovered before timeout"
                    )
                return
            if self.engine.is_complete():
                job = self.jobs.get(active.job_id)
                if job is not None:
                    self.lifecycle.complete(job, self._sample_progress())
                self.engine.stop_active_torrent()
                self.active = None
                self._sync_runtime_state()
                self.logger.info("job completed job_id=%s", active.job_id)
                return
            now = time.monotonic()
            if now - active.last_persisted >= self.settings.progress_snapshot_seconds:
                job = self.jobs.get(active.job_id)
                if job is not None:
                    self.lifecycle.progress(job, self.engine.get_progress())
                active.last_persisted = now
        except Exception as exc:
            self._fail_active(exc)

    def _fail_active(self, error: BaseException) -> None:
        if self.active is None:
            return
        active = self.active
        try:
            if self.jobs is not None and self.lifecycle is not None:
                job = self.jobs.get(active.job_id)
                if job is not None and job.status not in {
                    JobStatus.COMPLETED,
                    JobStatus.FAILED,
                    JobStatus.INTERRUPTED,
                }:
                    self.lifecycle.fail(
                        job,
                        error_code_for(error),
                        redact_sensitive(str(error))[:500],
                        self._sample_progress(),
                    )
                    self.logger.info("job failed job_id=%s", active.job_id)
        except Exception as exc:
            self._database_healthy = False
            self.logger.error(
                "unable to persist failed job %s: %s", active.job_id, redact_sensitive(str(exc))
            )
            # A required write may fail transiently after the bounded repository
            # retry. Make one distinct best-effort DATABASE_ERROR transition so
            # a recovered database records why the torrent was stopped. Never
            # loop if that terminal attempt also fails.
            try:
                if self.jobs is not None and self.lifecycle is not None:
                    recovered = self.jobs.get(active.job_id)
                    if recovered is not None and recovered.status not in {
                        JobStatus.COMPLETED,
                        JobStatus.FAILED,
                        JobStatus.INTERRUPTED,
                    }:
                        self.lifecycle.fail(
                            recovered,
                            JobErrorCode.DATABASE_ERROR,
                            "database persistence failed",
                            self._sample_progress(),
                        )
            except Exception as terminal_error:
                self.logger.error(
                    "unable to persist database failure for %s: %s",
                    active.job_id,
                    redact_sensitive(str(terminal_error)),
                )
        finally:
            if self.engine is not None:
                self.engine.stop_active_torrent()
            self.active = None
            self._sync_runtime_state()

    def _interrupt_active(self) -> None:
        if self.active is None:
            return
        active = self.active
        try:
            if self.jobs is not None and self.lifecycle is not None:
                job = self.jobs.get(active.job_id)
                if job is not None and job.status not in {
                    JobStatus.COMPLETED,
                    JobStatus.FAILED,
                    JobStatus.INTERRUPTED,
                }:
                    event = JobEvent(
                        id=0,
                        job_id=job.id,
                        event_type=JobEventType.DAEMON_SHUTDOWN_INTERRUPTED_JOB,
                        from_status=job.status,
                        to_status=JobStatus.INTERRUPTED,
                        message="Daemon stopped while job was active",
                        details=None,
                        created_at=datetime.now(UTC),
                    )
                    self.jobs.interrupt(
                        job.id,
                        job.status,
                        event,
                        self._sample_progress(),
                    )
        except Exception as exc:
            self._database_healthy = False
            self.logger.error(
                "unable to persist shutdown interruption for %s: %s",
                active.job_id,
                redact_sensitive(str(exc)),
            )
        finally:
            if self.engine is not None:
                self.engine.stop_active_torrent()
            self.active = None
            self._sync_runtime_state()

    def _sample_progress(self) -> DownloadProgress | None:
        """Take a best-effort final sample without preventing terminal writes."""

        if self.engine is None:
            return None
        try:
            return self.engine.get_progress()
        except Exception as exc:
            self.logger.warning("unable to sample torrent progress: %s", redact_sensitive(str(exc)))
            return None

    def _reconcile_stale_jobs(self) -> None:
        assert self.jobs is not None
        reconciled = 0
        for job in self.jobs.list_transient():
            if job.status not in {
                JobStatus.CREATED,
                JobStatus.VALIDATING,
                JobStatus.FETCHING_METADATA,
                JobStatus.DOWNLOADING,
            }:
                continue
            event = JobEvent(
                id=0,
                job_id=job.id,
                event_type=JobEventType.STALE_JOB_RECONCILED,
                from_status=job.status,
                to_status=JobStatus.INTERRUPTED,
                message=(
                    "Previous daemon terminated before clean shutdown; "
                    "automatic recovery is unavailable"
                ),
                details=None,
                created_at=datetime.now(UTC),
            )
            self.jobs.interrupt(job.id, job.status, event)
            reconciled += 1
        self.logger.info("stale jobs reconciled count=%s", reconciled)

    def _inspect_start(self, query: InspectStartParams) -> dict[str, Any]:
        if self.active is not None or self.inspection is not None:
            raise DaemonBusyError("The daemon is busy with another torrent")
        source_type = (
            TorrentSourceType.MAGNET if query.source_type == "magnet" else TorrentSourceType.FILE
        )
        source = TorrentSource(source_type, query.source_value)
        if source_type is TorrentSourceType.FILE:
            # Keep file inspection session-free, but apply the same source
            # validation and stable INVALID_SOURCE classification as jobs.
            parsed = parse_torrent_source(query.source_value)
            try:
                params = lt.load_torrent_file(str(parsed.value))
                metadata = metadata_from_info(params.ti)
            except Exception as exc:
                raise InvalidTorrentError(f"unable to load torrent metadata: {exc}") from exc
            inspection_id = uuid4()
            self.inspection_result = Inspection(
                inspection_id=inspection_id,
                source=parsed,
                settings=TorrentSettings(),
                started=time.monotonic(),
                metadata=_metadata_dict(metadata),
                finished_at=time.monotonic(),
            )
            return {
                "inspection_id": str(inspection_id),
                "state": "complete",
                "metadata": _metadata_dict(metadata),
            }
        assert self.engine is not None
        source = parse_torrent_source(query.source_value)
        if source.type is not TorrentSourceType.MAGNET:
            raise DaemonError("INVALID_SOURCE", "metadata inspection requires a magnet URI")
        settings = torrent_settings(query.settings)
        self._set_debug_logging(query.settings.debug)
        self.engine.apply_settings(settings)
        self.engine.start(source, Path.cwd(), metadata_only=True)
        inspection = Inspection(uuid4(), source, settings, time.monotonic())
        self.inspection = inspection
        return {"inspection_id": str(inspection.inspection_id), "state": "pending"}

    def _inspect_get(self, query: InspectOperationParams) -> dict[str, Any]:
        inspection = self.inspection
        if inspection is not None and inspection.inspection_id == query.inspection_id:
            return {"inspection_id": str(query.inspection_id), "state": "pending"}
        result = self.inspection_result
        if result is None or result.inspection_id != query.inspection_id:
            raise DaemonError("INSPECTION_NOT_FOUND", "metadata inspection was not found")
        if result.error:
            return {
                "inspection_id": str(query.inspection_id),
                "state": "failed",
                "error": result.error,
            }
        if result.metadata:
            return {
                "inspection_id": str(query.inspection_id),
                "state": "complete",
                "metadata": result.metadata,
            }
        return {"inspection_id": str(query.inspection_id), "state": "pending"}

    def _inspect_cancel(self, query: InspectOperationParams) -> dict[str, Any]:
        if self.inspection is not None and self.inspection.inspection_id == query.inspection_id:
            self._cancel_inspection()
            return {"cancelled": True}
        if (
            self.inspection_result is not None
            and self.inspection_result.inspection_id == query.inspection_id
        ):
            # A completed/failed result is retained for idempotent ``get``
            # calls. It is not an active operation and therefore cannot be
            # cancelled; TTL expiry removes it automatically.
            return {"cancelled": False}
        return {"cancelled": False}

    def _tick_inspection(self) -> None:
        assert self.inspection is not None and self.engine is not None
        try:
            events = self.engine.process_alerts()
            for event in events:
                if event.severity.value == "fatal":
                    self.inspection.error = redact_sensitive(event.message)[:500]
                    self.engine.stop_active_torrent()
                    self.inspection.finished_at = time.monotonic()
                    self._finish_inspection()
                    return
            metadata = self.engine.get_metadata()
            if metadata is not None:
                self.inspection.metadata = {
                    **_metadata_dict(metadata),
                }
                self.engine.stop_active_torrent()
                self.inspection.finished_at = time.monotonic()
                self._finish_inspection()
            elif (
                time.monotonic() - self.inspection.started
                >= self.inspection.settings.metadata_timeout
            ):
                self.inspection.error = "torrent metadata was not discovered before timeout"
                self.engine.stop_active_torrent()
                self.inspection.finished_at = time.monotonic()
                self._finish_inspection()
        except Exception as exc:
            self.inspection.error = redact_sensitive(str(exc))[:500]
            self.engine.stop_active_torrent()
            self.inspection.finished_at = time.monotonic()
            self._finish_inspection()

    def _cancel_inspection(self) -> None:
        if self.engine is not None:
            self.engine.stop_active_torrent()
        self.inspection = None

    def _finish_inspection(self) -> None:
        inspection = self.inspection
        if inspection is None:
            return
        self.inspection_result = inspection
        self.inspection = None

    def _expire_inspection_result(self) -> None:
        result = self.inspection_result
        if (
            result is not None
            and result.finished_at is not None
            and time.monotonic() - result.finished_at > 60
        ):
            self.inspection_result = None

    def _set_debug_logging(self, enabled: bool) -> None:
        level = logging.DEBUG if enabled else logging.INFO
        self.logger.setLevel(level)
        for handler in self.logger.handlers:
            handler.setLevel(level)


def _metadata_dict(metadata: Any) -> dict[str, Any]:
    return {
        "name": metadata.name,
        "total_size": metadata.total_size,
        "file_count": metadata.file_count,
        "piece_count": metadata.piece_count,
        "info_hashes": {"v1": metadata.info_hashes.v1, "v2": metadata.info_hashes.v2},
        "tracker_count": metadata.tracker_count,
    }
