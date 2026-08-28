from __future__ import annotations

import logging
import os
import time
from contextlib import suppress
from copy import deepcopy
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
from torrent_cli.downloads.manager import ConcurrentDownloadManager
from torrent_cli.downloads.models import (
    ActiveJobSnapshot,
    ActiveTorrentRuntime,
    TorrentIdentity,
)
from torrent_cli.engine.alerts import redact_sensitive
from torrent_cli.engine.client import TorrentEngine, metadata_from_info
from torrent_cli.engine.handles import TorrentHandleRef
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
from torrent_cli.ipc.errors import (
    ActiveDownloadLimitError,
    DaemonBusyError,
    DaemonError,
    TorrentAlreadyActiveError,
)
from torrent_cli.ipc.schemas import (
    IPC_CAPABILITIES,
    DashboardSnapshotParams,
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
from torrent_cli.models.progress import DownloadProgress, TorrentState
from torrent_cli.models.source import TorrentSource, TorrentSourceType
from torrent_cli.services.errors import error_code_for
from torrent_cli.services.job_lifecycle import JobLifecycleService
from torrent_cli.services.job_service import JobService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.utils.job_output import job_to_dict
from torrent_cli.utils.job_sources import JobSubmission
from torrent_cli.utils.paths import normalize_path, resolve_output_directory


@dataclass
class Inspection:
    inspection_id: UUID
    source: TorrentSource
    settings: TorrentSettings
    started: float
    handle_ref: TorrentHandleRef | None = None
    metadata: dict[str, Any] | None = None
    error: str | None = None
    finished_at: float | None = None
    debug: bool = False


def torrent_settings(
    params: TorrentSettingsParams, *, default_listen_port: int = 6881
) -> TorrentSettings:
    # An omitted per-job port follows the already-bound daemon session.  The
    # first session starts at 6881; explicit ports are handled by admission.
    listen_port = params.listen_port or default_listen_port
    return TorrentSettings(
        listen_port_start=listen_port,
        listen_port_end=min(listen_port + 10, 65535),
        enable_dht=not params.no_dht,
        enable_pex=not params.no_pex,
        enable_lsd=not params.no_lsd,
        max_connections=params.connections,
        download_limit=params.download_limit,
        upload_limit=params.upload_limit,
        metadata_timeout=params.metadata_timeout,
        requested_listen_port=params.listen_port,
    )


class DaemonRuntime:
    def __init__(self, *, settings: DaemonSettings | None = None) -> None:
        self.settings = settings or DaemonSettings.from_environment()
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
            active_job_ids=(),
            max_active_downloads=self.settings.max_active_downloads,
        )
        self.manager = ConcurrentDownloadManager(self.settings.max_active_downloads)
        self.inspection: Inspection | None = None
        self.inspection_result: Inspection | None = None
        self._inspection_results: dict[UUID, Inspection] = {}
        self._recent_completed: list[Any] = []
        self._dashboard_cache: dict[str, Any] | None = None
        self._shutdown = False
        self._shutdown_job_ids: tuple[str, ...] = ()
        self._closed = False
        self._database_healthy = True
        self._engine_healthy = False
        self._ipc_healthy = False
        self._main_loop_healthy = False

    @property
    def active(self) -> ActiveTorrentRuntime | None:
        """Compatibility view for callers that only need the oldest runtime."""

        return self.manager.all()[0] if self.manager.count() else None

    @property
    def registry(self) -> Any:
        """Compatibility view; lifecycle code uses ``ConcurrentDownloadManager``."""

        return self.manager.registry

    def initialize(self) -> None:
        self.logger = configure_daemon_logging()
        self.logger.info("daemon startup requested")
        if not self.lock.acquire():
            raise RuntimeError("another torrent daemon is already running")
        self.logger.info("singleton lock acquired")
        try:
            self.database = Database()
            self.database.initialize()
            self.jobs = JobRepository(self.database)
            self.events = EventRepository(self.database)
            self.lifecycle = JobLifecycleService(self.jobs, self.events, self.logger)
            self.job_service = JobService(self.jobs)
            self._reconcile_stale_jobs()
            # Dashboard history is completion-oriented, not submission-time
            # oriented.  This keeps the cache stable across daemon restarts.
            self._recent_completed = self.jobs.list_history(JobStatus.COMPLETED, 20)
            key = load_or_create_key(get_ipc_key_path())
            self.engine = TorrentEngine(TorrentSettings(), self.logger, persistent=True)
            self._engine_healthy = True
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
            # Initialization is complete and ``run`` is the next operation in
            # the same daemon thread; publish the endpoint only after all
            # readiness health fields can report a usable main loop.
            self._main_loop_healthy = True
            self._set_state(DaemonState.RUNNING)
            self._refresh_dashboard_cache()
            write_endpoint(
                EndpointMetadata(
                    pid=os.getpid(),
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
        self._main_loop_healthy = True
        try:
            while not self._shutdown:
                for _ in range(self.settings.max_commands_per_tick):
                    try:
                        command = self.ipc.commands.get_nowait()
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
        self._refresh_dashboard_cache()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._shutdown = True
        self.logger.info("daemon cleanup starting")
        try:
            if self.state in {DaemonState.RUNNING, DaemonState.STOPPING}:
                self._set_state(DaemonState.STOPPING)
                self._interrupt_all()
                self._cancel_inspection()
                self.inspection_result = None
                self._inspection_results.clear()
            if self.engine is not None:
                try:
                    self.engine.shutdown()
                except Exception:
                    self._engine_healthy = False
                    self.logger.error("engine shutdown failed", exc_info=True)
                finally:
                    self._engine_healthy = False
                    # Once the session is closed no raw handle can remain
                    # usable.  Clear any cleanup-pending runtimes so the
                    # daemon's in-memory state is consistent on exit.
                    for runtime in list(self.manager.all()):
                        self.manager.remove(runtime.job_id)
            if self.ipc is not None:
                try:
                    self.ipc.stop()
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
                self.database.dispose()
            self._dashboard_cache = None
        finally:
            self.lock.release()
            self.logger.info("daemon stopped")

    def _set_state(self, state: DaemonState) -> None:
        self.state = state
        self._sync_runtime_state()

    def _sync_runtime_state(self) -> None:
        snapshots = self._snapshots()
        self.runtime_state = DaemonRuntimeState(
            state=self.state,
            instance_id=self.instance_id,
            started_at=self.started_at,
            active_job_ids=tuple(item.job_id for item in snapshots),
            max_active_downloads=self.settings.max_active_downloads,
            download_rate_bps=sum(item.download_rate_bps for item in snapshots),
            upload_rate_bps=sum(item.upload_rate_bps for item in snapshots),
            peer_count=sum(item.peer_count for item in snapshots),
            seed_count=sum(item.seed_count for item in snapshots),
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
            response = self._error(
                request.request_id, exc.code, exc.message, exc.retryable, exc.details
            )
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
            self.logger.error(
                "IPC command failed request_id=%s", str(request.request_id)[:8], exc_info=True
            )
            response = self._error(request.request_id, "INTERNAL_ERROR", redact_sensitive(str(exc)))
        command.response.put(response)

    def _error(
        self,
        request_id: UUID,
        code: str,
        message: str,
        retryable: bool = False,
        details: dict[str, object] | None = None,
    ) -> IpcResponse:
        safe_message = redact_sensitive(message[:1000])
        try:
            error = IpcErrorResponse(
                code=code,
                message=safe_message,
                retryable=retryable,
                details=details,
            )
        except ValidationError:
            # Error details are untrusted data (for example a storage or
            # plugin exception).  Never let an over-sized detail object abort
            # command dispatch and strand the listener without a response.
            error = IpcErrorResponse(
                code=code,
                message=safe_message,
                retryable=retryable,
                details=None,
            )
        return IpcResponse(
            protocol_version=self.settings.protocol_version,
            request_id=request_id,
            ok=False,
            error=error,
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
                "pid": os.getpid(),
                "capabilities": sorted(IPC_CAPABILITIES),
            }
        if command == "system.status":
            EmptyParams.model_validate(params)
            self._sync_runtime_state()
            return self._status_result()
        if command == "system.shutdown":
            EmptyParams.model_validate(params)
            if not self._shutdown_job_ids:
                self._shutdown_job_ids = tuple(runtime.job_id for runtime in self.manager.all())
            self.request_shutdown()
            return {"status": "shutdown accepted", "active_job_ids": list(self._shutdown_job_ids)}
        if self.state is DaemonState.STOPPING and command in {"job.add", "metadata.inspect.start"}:
            raise DaemonError("DAEMON_STOPPING", "daemon is stopping", retryable=True)
        if not self._database_healthy and command.startswith("job."):
            raise DaemonError("DATABASE_ERROR", "daemon database is unhealthy")
        if command == "job.add":
            return self._add_job(JobAddParams.model_validate(params))
        if command == "job.list":
            query_list = JobListParams.model_validate(params)
            assert self.jobs is not None
            parsed = JobStatus(query_list.status.lower()) if query_list.status else None
            jobs = (
                self.jobs.list_history(parsed, query_list.limit)
                if query_list.terminal_only
                else self.jobs.list(parsed, query_list.limit)
            )
            return {"jobs": [job_to_dict(job) for job in jobs]}
        if command == "job.get":
            query_get = JobGetParams.model_validate(params)
            assert self.jobs is not None and self.events is not None
            job = self.jobs.get_by_identifier(query_get.identifier)
            payload = self._job_with_runtime(job)
            result: dict[str, Any] = {"job": payload}
            if query_get.events:
                result["events"] = [
                    self._event_dict(event) for event in self.events.list_for_job(job.id)
                ]
            return result
        if command == "dashboard.snapshot":
            query_snapshot = DashboardSnapshotParams.model_validate(params)
            return self._dashboard_result(query_snapshot.completed)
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
        existing = self.jobs.get_by_submission_id(submission_id)
        if existing is not None:
            return {"job_id": existing.id, "status": existing.status.value, "accepted": True}
        if self.inspection is not None:
            raise DaemonBusyError("The daemon is busy with metadata inspection")
        source_type = (
            TorrentSourceType.MAGNET if query.source_type == "magnet" else TorrentSourceType.FILE
        )
        source_value = query.source_value.strip()
        if source_type is TorrentSourceType.FILE:
            source_value = str(normalize_path(Path(source_value)))
        output_path = normalize_path(Path(query.output_path))
        identity = self._try_identity(source_type, source_value)
        owner = self.manager.duplicate_owner(identity)
        if owner is not None:
            raise TorrentAlreadyActiveError(owner)
        if self.manager.count() >= self.manager.max_active_downloads:
            raise ActiveDownloadLimitError(self.manager.count(), self.manager.max_active_downloads)
        if (
            query.settings.listen_port is not None
            and self.manager.count()
            and self.engine is not None
            and query.settings.listen_port != self.engine.session_listen_port
        ):
            raise DaemonBusyError("the session listen port is already in use by active torrents")
        if (
            query.settings.listen_port is not None
            and self.manager.count() == 0
            and self.engine is not None
        ):
            self.engine.configure_session_listen_port(query.settings.listen_port)
        settings = torrent_settings(
            query.settings,
            default_listen_port=(self.engine.session_listen_port if self.engine else 6881),
        )
        submission = JobSubmission(
            source_type,
            source_value,
            _source_fingerprint(source_type, source_value),
            output_path,
            submission_id,
        )
        job = self.job_service.create(submission, submission_id)
        runtime = ActiveTorrentRuntime(
            job_id=job.id,
            source_value=source_value,
            source_type=source_type,
            output_path=output_path,
            settings=settings,
            debug=query.settings.debug,
            identity=identity,
        )
        try:
            self.manager.accept(runtime)
        except Exception:
            with suppress(Exception):
                self.jobs.interrupt(
                    job.id,
                    JobStatus.CREATED,
                    _event_for(job, JobEventType.DOWNLOAD_INTERRUPTED, JobStatus.INTERRUPTED),
                )
            raise DaemonError("DATABASE_ERROR", "unable to reserve accepted job") from None
        self._reconfigure_session_limits()
        self._sync_debug_logging()
        self._sync_runtime_state()
        self._refresh_dashboard_cache()
        self.logger.info("job accepted job_id=%s", job.id)
        return {"job_id": job.id, "status": job.status.value, "accepted": True}

    def _tick(self) -> None:
        events = self.engine.process_alerts() if self.engine is not None else []
        self._process_alerts(events)
        if self.inspection is not None:
            self._tick_inspection()
        self.manager.tick(self._tick_runtime)
        self._expire_inspection_result()
        self._sync_runtime_state()
        self._refresh_dashboard_cache()

    def _process_alerts(self, events: list[Any]) -> None:
        for event in events:
            if event.kind.value in {"tracker_warning", "tracker_error"} and event.job_id:
                runtime = self.manager.get(event.job_id)
                if runtime is not None:
                    message = redact_sensitive(event.message)
                    if message in runtime.tracker_warnings_seen:
                        self.logger.debug(
                            "job_id=%s repeated tracker warning: %s", runtime.job_id, message
                        )
                    else:
                        # Keep a bounded set without evicting entries: once the
                        # cap is reached, later distinct warnings remain useful
                        # in debug logs but cannot create unbounded event rows
                        # or cause an old warning to be persisted twice.
                        if len(runtime.tracker_warnings_seen) < 64:
                            runtime.tracker_warnings_seen.add(message)
                            self.logger.warning("job_id=%s %s", runtime.job_id, message)
                            if self.lifecycle is not None:
                                try:
                                    self.lifecycle.add_event(
                                        runtime.job_id,
                                        JobEventType.TRACKER_WARNING,
                                        message,
                                        {"severity": event.severity.value, "recoverable": True},
                                    )
                                except StorageError:
                                    self._database_failure("unable to persist tracker warning")
                        else:
                            self.logger.debug(
                                "job_id=%s tracker warning persistence cap reached: %s",
                                runtime.job_id,
                                message,
                            )
            if event.severity.value != "fatal":
                continue
            if self.inspection is not None and event.handle_ref == self.inspection.handle_ref:
                self.inspection.error = redact_sensitive(event.message)[:500]
                self._finish_inspection()
            elif event.job_id:
                runtime = self.manager.get(event.job_id)
                failure: BaseException = (
                    MetadataUnavailableError(event.message)
                    if runtime is not None and runtime.phase is JobStatus.FETCHING_METADATA
                    else TorrentEngineError(event.message)
                )
                self._fail_runtime(event.job_id, failure)
            else:
                self.logger.error("global libtorrent failure: %s", redact_sensitive(event.message))
                self._engine_healthy = False
                for runtime in self.manager.all():
                    self._fail_runtime(runtime.job_id, TorrentEngineError(event.message))
                self.request_shutdown()

    def _tick_runtime(self, runtime: ActiveTorrentRuntime) -> None:
        try:
            if runtime.phase is JobStatus.CREATED:
                self._start_runtime(runtime)
                return
            if runtime.handle_ref is None or self.engine is None:
                raise TorrentEngineError("torrent handle is unavailable")
            if runtime.phase is JobStatus.FETCHING_METADATA:
                metadata = self.engine.get_metadata(runtime.handle_ref)
                if metadata is not None:
                    self._metadata_arrived(runtime, metadata)
                elif (
                    runtime.metadata_started is not None
                    and time.monotonic() - runtime.metadata_started
                    >= runtime.settings.metadata_timeout
                ):
                    raise MetadataUnavailableError(
                        "torrent metadata was not discovered before timeout"
                    )
                # Metadata discovery is an active runtime too. Persist its
                # peer/rate sample on the same independent three-second timer
                # used once payload downloading begins.
                progress = self._sample_runtime(runtime)
                if (
                    time.monotonic() - runtime.last_persisted
                    >= self.settings.progress_snapshot_seconds
                ):
                    self._persist_progress(runtime, progress)
                return
            progress = self._sample_runtime(runtime)
            complete = progress.state in {TorrentState.COMPLETED, TorrentState.SEEDING} or (
                progress.total_bytes > 0 and progress.downloaded_bytes >= progress.total_bytes
            )
            if complete:
                # Reuse the sample captured above.  A daemon tick must sample
                # each handle once so dashboard counters, persistence, and
                # terminal progress all describe the same instant.
                self._complete_runtime(runtime, progress)
            elif (
                time.monotonic() - runtime.last_persisted >= self.settings.progress_snapshot_seconds
            ):
                self._persist_progress(runtime, progress)
        except Exception as exc:
            self._fail_runtime(runtime.job_id, exc)

    def _start_runtime(self, runtime: ActiveTorrentRuntime) -> None:
        assert self.jobs is not None and self.lifecycle is not None and self.engine is not None
        job = self.jobs.get(runtime.job_id)
        if job is None:
            self.manager.remove(runtime.job_id)
            return
        runtime.display_name = job.name
        runtime.name_loaded = True
        job = self.lifecycle.transition(
            job, JobStatus.VALIDATING, JobEventType.VALIDATION_STARTED, "Validation started"
        )
        runtime.phase = JobStatus.VALIDATING
        source = parse_torrent_source(runtime.source_value)
        # The source type is part of the durable submission contract.  A
        # caller cannot smuggle a file through a magnet submission (or vice
        # versa) simply by disagreeing with the classified type in its IPC
        # envelope.
        if source.type is not runtime.source_type:
            if runtime.source_type is TorrentSourceType.MAGNET:
                raise InvalidMagnetError("source does not contain a magnet URI")
            raise InvalidTorrentError("source is not a torrent file")
        output = resolve_output_directory(runtime.output_path)
        runtime.output_path = output
        if source.type is TorrentSourceType.MAGNET:
            job = self.lifecycle.transition(
                job,
                JobStatus.FETCHING_METADATA,
                JobEventType.METADATA_FETCH_STARTED,
                "Fetching torrent metadata",
            )
            runtime.phase = JobStatus.FETCHING_METADATA
            runtime.metadata_started = time.monotonic()
        handle_ref = self.engine.add(
            job_id=runtime.job_id,
            source=source,
            output_directory=output,
            settings=runtime.settings,
        )
        try:
            self.manager.start(runtime.job_id, handle_ref)
        except Exception:
            try:
                self.engine.remove(handle_ref)
            except Exception as cleanup_error:
                # The registry never owned this handle, so explicitly mark
                # the session unhealthy if rollback of the add itself fails.
                # Shutdown will make one final attempt and close the session,
                # preventing a silently orphaned libtorrent torrent.
                self._engine_healthy = False
                self.logger.error(
                    "job_id=%s unable to roll back torrent handle: %s",
                    runtime.job_id,
                    redact_sensitive(str(cleanup_error)),
                )
                self.request_shutdown()
                raise TorrentEngineError("unable to clean up torrent handle") from cleanup_error
            raise
        self._reconfigure_session_limits()
        if source.type is TorrentSourceType.FILE:
            metadata = self.engine.get_metadata(handle_ref)
            if metadata is None:
                raise TorrentEngineError("torrent metadata is unavailable")
            self._metadata_arrived(runtime, metadata, enable_payload=False)
        self.logger.info("job started job_id=%s", runtime.job_id)

    def _metadata_arrived(
        self, runtime: ActiveTorrentRuntime, metadata: Any, *, enable_payload: bool = True
    ) -> None:
        assert self.jobs is not None and self.lifecycle is not None and self.engine is not None
        job = self.jobs.get(runtime.job_id)
        if job is None:
            return
        runtime.root_name = metadata.name
        runtime.display_name = metadata.name
        identity = TorrentIdentity(metadata.info_hashes.v1, metadata.info_hashes.v2)
        owner = self.manager.duplicate_owner(identity)
        if owner is not None and owner != runtime.job_id:
            raise TorrentEngineError("torrent identity is already active")
        self.manager.set_identity(runtime.job_id, identity)
        self._warn_root_collision(runtime)
        job = self.lifecycle.metadata(job, metadata)
        if enable_payload:
            self.engine.enable_payload_download(runtime.handle_ref)
        job = self.lifecycle.transition(
            job, JobStatus.DOWNLOADING, JobEventType.DOWNLOAD_STARTED, "Download started"
        )
        self.lifecycle.add_event(
            runtime.job_id, JobEventType.DAEMON_DOWNLOAD_STARTED, "Daemon started torrent payload"
        )
        runtime.phase = JobStatus.DOWNLOADING
        runtime.last_persisted = time.monotonic()

    def _sample_runtime(self, runtime: ActiveTorrentRuntime) -> DownloadProgress:
        assert self.engine is not None and self.jobs is not None
        assert runtime.handle_ref is not None
        progress = self.engine.status(runtime.handle_ref)
        # Once metadata has arrived the runtime owns the display name.  Avoid
        # opening a read session on every 200 ms tick just to render it.
        job = None
        if not runtime.name_loaded:
            job = self.jobs.get(runtime.job_id)
            runtime.display_name = job.name if job is not None else None
            runtime.name_loaded = True
        snapshot = ActiveJobSnapshot.from_progress(
            runtime.job_id,
            runtime.display_name,
            runtime.phase,
            progress,
            int(datetime.now(UTC).timestamp() * 1000),
        )
        self.manager.update(runtime.job_id, snapshot)
        runtime.last_sampled = time.monotonic()
        return progress

    def _sample_progress(self) -> DownloadProgress | None:
        """Compatibility helper for the former single-job controller."""

        runtime = self.active
        if runtime is None or self.engine is None or runtime.handle_ref is None:
            return None
        try:
            return self.engine.status(runtime.handle_ref)
        except Exception as exc:
            self.logger.warning(
                "job_id=%s unable to sample torrent progress: %s",
                runtime.job_id,
                redact_sensitive(str(exc)),
            )
            return None

    def _persist_progress(
        self, runtime: ActiveTorrentRuntime, progress: DownloadProgress | None = None
    ) -> None:
        assert self.jobs is not None
        if progress is None:
            progress = self._sample_runtime(runtime)
        self.jobs.update_progress_snapshot(runtime.job_id, progress)
        runtime.last_persisted = time.monotonic()

    def _remove_runtime_handle(self, runtime: ActiveTorrentRuntime) -> bool:
        """Remove a handle without releasing its registry slot prematurely."""

        if runtime.handle_ref is None:
            return True
        if self.engine is None:
            self.logger.error("job_id=%s engine unavailable during handle cleanup", runtime.job_id)
            self._engine_healthy = False
            self.request_shutdown()
            return False
        try:
            self.engine.remove(runtime.handle_ref)
            runtime.handle_ref = None
            return True
        except Exception as exc:
            self._engine_healthy = False
            self.logger.error(
                "job_id=%s unable to remove torrent handle: %s",
                runtime.job_id,
                redact_sensitive(str(exc)),
            )
            self.request_shutdown()
            return False

    def _complete_runtime(
        self, runtime: ActiveTorrentRuntime, progress: DownloadProgress | None = None
    ) -> None:
        assert self.jobs is not None and self.lifecycle is not None and self.engine is not None
        if progress is None:
            progress = self._sample_runtime(runtime)
        job = self.jobs.get(runtime.job_id)
        if job is not None and job.status not in {
            JobStatus.COMPLETED,
            JobStatus.FAILED,
            JobStatus.INTERRUPTED,
        }:
            self.lifecycle.complete(job, progress)
            completed = self.jobs.get(runtime.job_id)
            if completed is not None:
                self._recent_completed.insert(0, completed)
                self._recent_completed = self._recent_completed[:20]
        if not self.manager.finalize(runtime.job_id, self._remove_runtime_handle):
            return
        self._reconfigure_session_limits()
        self._sync_debug_logging()
        self.logger.info("job completed job_id=%s", runtime.job_id)

    def _fail_runtime(self, job_id: str, error: BaseException) -> None:
        runtime = self.manager.get(job_id)
        if runtime is None:
            return
        if isinstance(error, StorageError):
            self._database_healthy = False
        assert self.jobs is not None and self.lifecycle is not None
        progress: DownloadProgress | None = None
        if self.engine is not None and runtime.handle_ref is not None:
            with suppress(Exception):
                progress = self.engine.status(runtime.handle_ref)
        try:
            job = self.jobs.get(job_id)
            if job is not None and job.status not in {
                JobStatus.COMPLETED,
                JobStatus.FAILED,
                JobStatus.INTERRUPTED,
            }:
                self.lifecycle.fail(
                    job, error_code_for(error), redact_sensitive(str(error))[:500], progress
                )
                self.logger.info("job failed job_id=%s", job_id)
        except StorageError as exc:
            self._database_failure(exc)
        finally:
            self.manager.finalize(job_id, self._remove_runtime_handle)
            self._reconfigure_session_limits()
            self._sync_debug_logging()

    def _database_failure(self, error: BaseException | str) -> None:
        """Quiesce every runtime after a required persistence failure.

        Each terminal transition is attempted independently.  A broken
        database must never leave active libtorrent handles running, but a
        failed transition for one job must not prevent cleanup or an attempt
        for the remaining jobs.
        """

        self._database_healthy = False
        self.logger.error(
            "database failure; stopping active jobs: %s", redact_sensitive(str(error))
        )
        # Metadata inspection is an active session operation even though it is
        # non-persistent.  A database outage puts the daemon into a quiescent
        # state, so release that handle as well as download handles.
        if self.inspection is not None:
            self._cancel_inspection()
        for runtime in list(self.manager.all()):
            progress: DownloadProgress | None = None
            if self.engine is not None and runtime.handle_ref is not None:
                with suppress(Exception):
                    progress = self.engine.status(runtime.handle_ref)
            # Repository writes already perform one bounded lock retry.  Make
            # one additional, independent terminal attempt here so a short
            # outage that clears after the original write still leaves a
            # durable DATABASE_ERROR rather than a transient row.  Never loop
            # indefinitely while the database is unhealthy.
            for attempt in range(2):
                try:
                    job = self.jobs.get(runtime.job_id) if self.jobs is not None else None
                    if (
                        self.lifecycle is None
                        or job is None
                        or job.status
                        in {
                            JobStatus.COMPLETED,
                            JobStatus.FAILED,
                            JobStatus.INTERRUPTED,
                        }
                    ):
                        break
                    self.lifecycle.fail(
                        job,
                        JobErrorCode.DATABASE_ERROR,
                        "database persistence failed",
                        progress,
                    )
                    break
                except Exception as exc:
                    if attempt == 1:
                        self.logger.error(
                            "unable to persist database failure job_id=%s: %s",
                            runtime.job_id,
                            redact_sensitive(str(exc)),
                        )
            self.manager.finalize(runtime.job_id, self._remove_runtime_handle)
        self._reconfigure_session_limits()
        self._sync_debug_logging()

    def fail_active_jobs(self, error: BaseException) -> None:
        """Fail all active jobs after an unexpected daemon exception."""

        for runtime in self.manager.all():
            self._fail_runtime(runtime.job_id, error)

    def _interrupt_all(self) -> None:
        if self.jobs is None or self.lifecycle is None:
            return
        for runtime in self.manager.all():
            try:
                progress = None
                if self.engine is not None and runtime.handle_ref is not None:
                    with suppress(Exception):
                        progress = self.engine.status(runtime.handle_ref)
                job = self.jobs.get(runtime.job_id)
                if job is not None and job.status not in {
                    JobStatus.COMPLETED,
                    JobStatus.FAILED,
                    JobStatus.INTERRUPTED,
                }:
                    self.lifecycle.interrupt(
                        job,
                        progress,
                        event_type=JobEventType.DAEMON_SHUTDOWN_INTERRUPTED_JOB,
                        message="Download interrupted by daemon shutdown",
                    )
            except Exception as exc:
                self._database_healthy = False
                self.logger.error(
                    "unable to persist interruption job_id=%s: %s",
                    runtime.job_id,
                    redact_sensitive(str(exc)),
                )
            finally:
                runtime.terminal = True
                self.manager.finalize(runtime.job_id, self._remove_runtime_handle)
        self._reconfigure_session_limits()
        self._sync_debug_logging()

    def _inspect_start(self, query: InspectStartParams) -> dict[str, Any]:
        if self.manager.count() or self.inspection is not None:
            raise DaemonBusyError("The daemon is busy with another torrent")
        source_type = (
            TorrentSourceType.MAGNET if query.source_type == "magnet" else TorrentSourceType.FILE
        )
        parsed = parse_torrent_source(query.source_value)
        if parsed.type is not source_type:
            if source_type is TorrentSourceType.MAGNET:
                raise InvalidMagnetError("source does not contain a magnet URI")
            raise InvalidTorrentError("source is not a torrent file")
        if source_type is TorrentSourceType.FILE:
            try:
                metadata = metadata_from_info(lt.load_torrent_file(str(parsed.value)).ti)
            except Exception as exc:
                raise InvalidTorrentError(f"unable to load torrent metadata: {exc}") from exc
            inspection_id = uuid4()
            result = Inspection(
                inspection_id,
                parsed,
                TorrentSettings(),
                time.monotonic(),
                metadata=_metadata_dict(metadata),
                finished_at=time.monotonic(),
            )
            self._remember_inspection_result(result)
            return {
                "inspection_id": str(inspection_id),
                "state": "complete",
                "metadata": _metadata_dict(metadata),
            }
        assert self.engine is not None
        settings = torrent_settings(
            query.settings,
            default_listen_port=(self.engine.session_listen_port if self.engine else 6881),
        )
        # Discovery switches are per-torrent flags; changing the session-wide
        # DHT/PEX/LSD settings for an inspection would leak that request into
        # later downloads.  Only an explicitly requested idle listen port is
        # a session-wide rebind here.
        if query.settings.listen_port is not None:
            self.engine.configure_session_listen_port(query.settings.listen_port)
            settings = torrent_settings(
                query.settings, default_listen_port=query.settings.listen_port
            )
        self.engine.configure_session_connection_limit(settings.max_connections)
        handle_ref = self.engine.add(
            job_id=None,
            source=parsed,
            output_directory=Path.cwd(),
            metadata_only=True,
            settings=settings,
        )
        inspection = Inspection(
            uuid4(),
            parsed,
            settings,
            time.monotonic(),
            handle_ref=handle_ref,
            debug=query.settings.debug,
        )
        self.inspection = inspection
        self._sync_debug_logging()
        return {"inspection_id": str(inspection.inspection_id), "state": "pending"}

    def _tick_inspection(self) -> None:
        assert self.inspection is not None and self.engine is not None
        inspection = self.inspection
        if inspection.handle_ref is None:
            return
        try:
            metadata = self.engine.get_metadata(inspection.handle_ref)
            if metadata is not None:
                inspection.metadata = _metadata_dict(metadata)
                inspection.finished_at = time.monotonic()
                self._finish_inspection()
            elif time.monotonic() - inspection.started >= inspection.settings.metadata_timeout:
                inspection.error = "torrent metadata was not discovered before timeout"
                inspection.finished_at = time.monotonic()
                self._finish_inspection()
        except Exception as exc:
            inspection.error = redact_sensitive(str(exc))[:500]
            inspection.finished_at = time.monotonic()
            self._finish_inspection()

    def _inspect_get(self, query: InspectOperationParams) -> dict[str, Any]:
        inspection = self.inspection
        if inspection is not None and inspection.inspection_id == query.inspection_id:
            return {"inspection_id": str(query.inspection_id), "state": "pending"}
        result = self._inspection_results.get(query.inspection_id)
        if (
            result is None
            and self.inspection_result is not None
            and self.inspection_result.inspection_id == query.inspection_id
        ):
            # Compatibility for callers/tests that assigned the historical
            # single retained-result attribute directly.
            result = self.inspection_result
        if result is None:
            raise DaemonError("INSPECTION_NOT_FOUND", "metadata inspection was not found")
        if result.error:
            return {
                "inspection_id": str(query.inspection_id),
                "state": "failed",
                "error": result.error,
            }
        return (
            {
                "inspection_id": str(query.inspection_id),
                "state": "complete",
                "metadata": result.metadata,
            }
            if result.metadata
            else {"inspection_id": str(query.inspection_id), "state": "pending"}
        )

    def _inspect_cancel(self, query: InspectOperationParams) -> dict[str, Any]:
        if self.inspection is not None and self.inspection.inspection_id == query.inspection_id:
            self._cancel_inspection()
            return {"cancelled": True}
        return {"cancelled": False}

    def _cancel_inspection(self) -> None:
        inspection = self.inspection
        if inspection is None:
            return
        if self.engine is not None and inspection.handle_ref is not None:
            try:
                self.engine.remove(inspection.handle_ref)
            except Exception as exc:
                # A failed cleanup means the session may still own a handle.
                # Release the logical inspection slot nevertheless, but make
                # the engine unhealthy and let normal shutdown close it.
                self._engine_healthy = False
                self.logger.error(
                    "inspection handle cleanup failed inspection_id=%s: %s",
                    str(inspection.inspection_id)[:8],
                    redact_sensitive(str(exc)),
                )
                self.request_shutdown()
        self.inspection = None
        self._reconfigure_session_limits()
        self._sync_debug_logging()

    def _finish_inspection(self) -> None:
        inspection = self.inspection
        if inspection is None:
            return
        if self.engine is not None and inspection.handle_ref is not None:
            try:
                self.engine.remove(inspection.handle_ref)
            except Exception as exc:
                self._engine_healthy = False
                self.logger.error(
                    "inspection handle cleanup failed inspection_id=%s: %s",
                    str(inspection.inspection_id)[:8],
                    redact_sensitive(str(exc)),
                )
                self.request_shutdown()
        # Retain the result even if handle cleanup failed; callers can still
        # retrieve a completed/failed inspection while the daemon quiesces.
        self._remember_inspection_result(inspection)
        self.inspection = None
        self._reconfigure_session_limits()
        self._sync_debug_logging()

    def _remember_inspection_result(self, result: Inspection) -> None:
        self._inspection_results[result.inspection_id] = result
        self.inspection_result = result

    def _expire_inspection_result(self) -> None:
        now = time.monotonic()
        for inspection_id, result in list(self._inspection_results.items()):
            if result.finished_at is not None and now - result.finished_at > 60:
                del self._inspection_results[inspection_id]
        latest = self.inspection_result
        if latest is not None:
            retained = self._inspection_results.get(latest.inspection_id)
            if retained is None or (
                retained.finished_at is not None and now - retained.finished_at > 60
            ):
                self.inspection_result = None

    def _reconcile_stale_jobs(self) -> None:
        assert self.jobs is not None
        for job in self.jobs.list_transient():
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

    def _try_identity(
        self, source_type: TorrentSourceType, source_value: str
    ) -> TorrentIdentity | None:
        try:
            if source_type is TorrentSourceType.FILE:
                metadata = metadata_from_info(lt.load_torrent_file(source_value).ti)
                if metadata.info_hashes.v1 or metadata.info_hashes.v2:
                    return TorrentIdentity(metadata.info_hashes.v1, metadata.info_hashes.v2)
                return None
            params = lt.parse_magnet_uri(source_value)
            hashes = params.info_hashes
            return TorrentIdentity(
                hashes.v1.to_bytes().hex() if hashes.has_v1() else None,
                hashes.v2.to_bytes().hex() if hashes.has_v2() else None,
            )
        except Exception:
            return None

    def _reconfigure_session_limits(self) -> None:
        if self.engine is not None:
            maximum = max(
                (runtime.settings.max_connections for runtime in self.manager.all()),
                default=250,
            )
            self.engine.configure_session_connection_limit(maximum)

    def _sync_debug_logging(self) -> None:
        """Keep daemon diagnostics enabled while any runtime requests debug."""

        enabled = any(runtime.debug for runtime in self.manager.all()) or (
            self.inspection is not None and self.inspection.debug
        )
        level = logging.DEBUG if enabled else logging.INFO
        self.logger.setLevel(level)
        for handler in self.logger.handlers:
            handler.setLevel(level)

    def _refresh_dashboard_cache(self) -> None:
        """Capture one coherent, daemon-thread-owned dashboard snapshot.

        The IPC listener only serializes this cache.  It never samples
        libtorrent or queries SQLite, so a dashboard request cannot observe a
        half-updated set of active rows or introduce persistence work.
        """

        snapshots = self._snapshots()
        aggregate = self.manager.aggregate(tuple(snapshots))
        self._dashboard_cache = {
            "daemon_instance_id": str(self.instance_id),
            "state": self.state.value,
            "uptime_seconds": max(0, int((datetime.now(UTC) - self.started_at).total_seconds())),
            "sampled_at": int(datetime.now(UTC).timestamp() * 1000),
            "active_count": aggregate.active_count,
            "max_active_downloads": self.settings.max_active_downloads,
            "aggregate": {
                "active_count": aggregate.active_count,
                "download_rate_bps": aggregate.total_download_rate_bps,
                "upload_rate_bps": aggregate.total_upload_rate_bps,
                "peer_count": aggregate.total_peers,
                "seed_count": aggregate.total_seeds,
            },
            "active": [self._active_payload(item) for item in snapshots],
            "recent_completed": [job_to_dict(job) for job in self._recent_completed[:20]],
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

    def _warn_root_collision(self, runtime: ActiveTorrentRuntime) -> None:
        if not runtime.root_name:
            return
        for other in self.manager.all():
            if (
                other.job_id != runtime.job_id
                and other.output_path == runtime.output_path
                and other.root_name == runtime.root_name
            ):
                self.logger.warning(
                    "job_id=%s potential file collision with job_id=%s root=%s",
                    runtime.job_id,
                    other.job_id,
                    redact_sensitive(runtime.root_name),
                )

    def _snapshots(self) -> list[ActiveJobSnapshot]:
        result: list[ActiveJobSnapshot] = []
        for runtime in self.manager.all():
            if runtime.snapshot is not None:
                result.append(runtime.snapshot)
            else:
                result.append(
                    ActiveJobSnapshot(
                        runtime.job_id,
                        None,
                        runtime.phase,
                        None,
                        0,
                        None,
                        0,
                        0,
                        0,
                        0,
                        None,
                        int(datetime.now(UTC).timestamp() * 1000),
                    )
                )
        return result

    def _status_result(self) -> dict[str, Any]:
        snapshots = self._snapshots()
        return {
            "state": self.state.value,
            "pid": os.getpid(),
            "instance_id": str(self.instance_id),
            "uptime_seconds": max(0, int((datetime.now(UTC) - self.started_at).total_seconds())),
            "app_version": __version__,
            "protocol_version": self.settings.protocol_version,
            "active_count": len(snapshots),
            "max_active_downloads": self.settings.max_active_downloads,
            "download_rate_bps": sum(item.download_rate_bps for item in snapshots),
            "upload_rate_bps": sum(item.upload_rate_bps for item in snapshots),
            "peer_count": sum(item.peer_count for item in snapshots),
            "seed_count": sum(item.seed_count for item in snapshots),
            "active_jobs": [self._active_payload(item) for item in snapshots],
            "capabilities": sorted(IPC_CAPABILITIES),
            "database": "healthy" if self._database_healthy else "unhealthy",
            "engine": "healthy" if self._engine_healthy else "unavailable",
            "ipc": "healthy"
            if self._ipc_healthy and self.ipc and self.ipc.thread and self.ipc.thread.is_alive()
            else "unavailable",
            "main_loop": "healthy" if self._main_loop_healthy else "starting",
        }

    def _dashboard_result(self, completed: int) -> dict[str, Any]:
        if self._dashboard_cache is None:
            self._refresh_dashboard_cache()
        assert self._dashboard_cache is not None
        result = deepcopy(self._dashboard_cache)
        result["recent_completed"] = result["recent_completed"][:completed]
        return result

    def _active_payload(self, snapshot: ActiveJobSnapshot) -> dict[str, Any]:
        display_status = snapshot.display_state or snapshot.status.value
        # A committed job reserves its active slot before the first control
        # tick.  Expose that short-lived reservation as validation in runtime
        # views so clients never present an accepted job as an idle/queued
        # state (the persisted lifecycle status remains CREATED).
        if display_status == JobStatus.CREATED.value:
            display_status = JobStatus.VALIDATING.value
        return {
            "id": snapshot.job_id,
            "name": snapshot.name,
            "status": display_status,
            "progress": snapshot.progress,
            "wanted_done_bytes": snapshot.wanted_done_bytes,
            "wanted_total_bytes": snapshot.wanted_total_bytes,
            "download_rate_bps": snapshot.download_rate_bps,
            "upload_rate_bps": snapshot.upload_rate_bps,
            "peer_count": snapshot.peer_count,
            "seed_count": snapshot.seed_count,
            "eta_seconds": snapshot.eta_seconds,
        }

    def _job_with_runtime(self, job: Any) -> dict[str, Any]:
        payload = job_to_dict(job)
        runtime = self.manager.get(job.id)
        if runtime is not None and runtime.phase is JobStatus.CREATED:
            # Admission reserves a runtime slot before the first control-loop
            # validation tick.  Keep the persisted state as CREATED, but make
            # online status views describe the reservation as validation
            # rather than an apparently idle job.
            payload["status"] = JobStatus.VALIDATING.value
        if runtime is not None and runtime.snapshot is not None:
            snapshot = runtime.snapshot
            payload.update(
                progress=snapshot.progress,
                wanted_done_bytes=snapshot.wanted_done_bytes,
                wanted_total_bytes=snapshot.wanted_total_bytes,
                download_rate_bps=snapshot.download_rate_bps,
                upload_rate_bps=snapshot.upload_rate_bps,
                peer_count=snapshot.peer_count,
                seed_count=snapshot.seed_count,
            )
        return payload

    @staticmethod
    def _event_dict(event: JobEvent) -> dict[str, Any]:
        return {
            "id": event.id,
            "job_id": event.job_id,
            "event_type": event.event_type.value,
            "from_status": event.from_status.value if event.from_status else None,
            "to_status": event.to_status.value if event.to_status else None,
            "message": event.message,
            "details": event.details,
            "created_at": event.created_at.isoformat(),
        }


def _source_fingerprint(source_type: TorrentSourceType, value: str) -> str:
    import hashlib

    canonical = (
        f"magnet:{value}"
        if source_type is TorrentSourceType.MAGNET
        else f"torrent_file:{os.path.normcase(value)}"
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _event_for(job: Any, event_type: JobEventType, to_status: JobStatus) -> JobEvent:
    return JobEvent(
        0,
        job.id,
        event_type,
        job.status,
        to_status,
        "Download interrupted by daemon",
        None,
        datetime.now(UTC),
    )


def _metadata_dict(metadata: Any) -> dict[str, Any]:
    return {
        "name": metadata.name,
        "total_size": metadata.total_size,
        "file_count": metadata.file_count,
        "piece_count": metadata.piece_count,
        "info_hashes": {"v1": metadata.info_hashes.v1, "v2": metadata.info_hashes.v2},
        "tracker_count": metadata.tracker_count,
    }
