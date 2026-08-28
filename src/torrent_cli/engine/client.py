from __future__ import annotations

import logging
import warnings
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import libtorrent as lt

from torrent_cli.engine.alerts import EventSeverity, classify_alert
from torrent_cli.engine.handles import TorrentHandleRef
from torrent_cli.engine.session import apply_session_settings, create_session
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.engine.status import progress_from_status
from torrent_cli.exceptions.torrent import (
    InsufficientDiskSpaceError,
    InvalidMagnetError,
    InvalidTorrentError,
    MetadataUnavailableError,
    TorrentEngineError,
)
from torrent_cli.models.events import EngineEvent, EngineEventType
from torrent_cli.models.progress import DownloadProgress, TorrentState
from torrent_cli.models.source import TorrentSource, TorrentSourceType
from torrent_cli.models.torrent import InfoHashes, TorrentMetadata
from torrent_cli.utils.paths import ensure_disk_space, resolve_output_directory

logger = logging.getLogger(__name__)


def _hashes(info_hashes: Any) -> InfoHashes:
    v1 = info_hashes.v1.to_bytes().hex() if info_hashes.has_v1() else None
    v2 = info_hashes.v2.to_bytes().hex() if info_hashes.has_v2() else None
    return InfoHashes(v1=v1, v2=v2)


def metadata_from_info(torrent: Any) -> TorrentMetadata:
    if torrent is None or not torrent.is_valid():
        raise TorrentEngineError("torrent metadata is unavailable")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        trackers = list(torrent.trackers())
    return TorrentMetadata(
        name=str(torrent.name()),
        total_size=max(int(torrent.total_size()), 0),
        file_count=max(int(torrent.num_files()), 0),
        piece_count=max(int(torrent.num_pieces()), 0),
        info_hashes=_hashes(torrent.info_hashes()),
        tracker_count=len(trackers),
    )


def _set_common_params(params: Any, settings: TorrentSettings) -> None:
    params.max_connections = settings.max_connections
    params.download_limit = settings.download_limit
    params.upload_limit = settings.upload_limit
    if not settings.enable_pex:
        params.flags |= lt.torrent_flags.disable_pex
    if not settings.enable_dht:
        params.flags |= lt.torrent_flags.disable_dht
    if not settings.enable_lsd:
        params.flags |= lt.torrent_flags.disable_lsd


class TorrentEngine:
    """Application-facing wrapper around one long-lived multi-torrent session."""

    def __init__(
        self,
        settings: TorrentSettings,
        logger_: logging.Logger | None = None,
        *,
        persistent: bool = False,
    ) -> None:
        self.settings = settings
        self._logger = logger_ or logger
        self._session: lt.session | None = None
        self._handles: dict[str, Any] = {}
        self._owners: dict[str, str | None] = {}
        self._metadata: dict[str, TorrentMetadata] = {}
        self._outputs: dict[str, Path] = {}
        self._payload_enabled: set[str] = set()
        self._stopped = False
        self._default_ref: TorrentHandleRef | None = None
        if persistent:
            self._session = create_session(settings)

    @property
    def session_listen_port(self) -> int:
        if self._session is not None:
            with suppress(Exception):
                port = int(self._session.listen_port())
                if 1 <= port <= 65535:
                    return port
        return self.settings.listen_port_start

    def add(
        self,
        *,
        job_id: str | None,
        source: TorrentSource,
        output_directory: Path,
        metadata_only: bool = False,
        settings: TorrentSettings | None = None,
    ) -> TorrentHandleRef:
        if self._stopped:
            raise TorrentEngineError("torrent engine has been shut down")
        effective_settings = settings or self.settings
        if self._session is None:
            raise TorrentEngineError("torrent engine session has not been initialized")
        internal_id = str(uuid4())
        ref = TorrentHandleRef(internal_id)
        output = resolve_output_directory(output_directory)
        self._outputs[internal_id] = output
        try:
            if source.type is TorrentSourceType.FILE:
                params = lt.load_torrent_file(str(Path(source.value)))
                metadata = metadata_from_info(params.ti)
                self._metadata[internal_id] = metadata
                if metadata_only:
                    return ref
                ensure_disk_space(output, metadata.total_size)
                params.save_path = str(output)
                _set_common_params(params, effective_settings)
                params.flags &= ~lt.torrent_flags.paused
            elif source.type is TorrentSourceType.MAGNET:
                try:
                    params = lt.parse_magnet_uri(str(source.value))
                except Exception as exc:
                    raise InvalidMagnetError(f"unable to parse magnet URI: {exc}") from exc
                params.save_path = str(output)
                _set_common_params(params, effective_settings)
                params.flags |= lt.torrent_flags.upload_mode
                params.flags &= ~(lt.torrent_flags.auto_managed | lt.torrent_flags.paused)
            else:
                raise TorrentEngineError(f"unsupported source type: {source.type}")
            handle = self._session.add_torrent(params)
            self._handles[internal_id] = handle
            self._owners[internal_id] = job_id
            if source.type is TorrentSourceType.FILE:
                self._payload_enabled.add(internal_id)
            self._log_discovery_configuration(job_id, effective_settings)
            self._logger.info("torrent handle added job_id=%s", job_id or "inspection")
            return ref
        except (
            InvalidMagnetError,
            InvalidTorrentError,
            InsufficientDiskSpaceError,
            TorrentEngineError,
        ):
            self._discard_ref(ref)
            raise
        except Exception as exc:
            self._discard_ref(ref)
            raise InvalidTorrentError(f"unable to add torrent: {exc}") from exc

    def start(
        self,
        source: TorrentSource,
        output_directory: Path,
        metadata_only: bool = False,
    ) -> None:
        if self._default_ref is not None:
            raise TorrentEngineError("torrent engine already has an active torrent")
        # ``start`` is retained as a compatibility adapter for callers from
        # Milestone 1.  The daemon never uses it; all daemon additions go
        # through ``add`` on the session created during initialization.
        if self._session is None:
            self._session = create_session(self.settings)
        self._default_ref = self.add(
            job_id=None,
            source=source,
            output_directory=output_directory,
            metadata_only=metadata_only,
        )

    def _ref(self, ref: TorrentHandleRef | None) -> TorrentHandleRef:
        selected = ref or self._default_ref
        if selected is None:
            raise TorrentEngineError("torrent handle is not available")
        if selected.internal_id not in self._handles and selected.internal_id not in self._metadata:
            raise TorrentEngineError("torrent handle is not available")
        return selected

    def get_metadata(self, ref: TorrentHandleRef | None = None) -> TorrentMetadata | None:
        selected = self._ref(ref)
        cached = self._metadata.get(selected.internal_id)
        if cached is not None:
            return cached
        handle = self._handles.get(selected.internal_id)
        if handle is None:
            return None
        torrent = handle.torrent_file()
        if torrent is None:
            return None
        try:
            metadata = metadata_from_info(torrent)
        except TorrentEngineError:
            return None
        self._metadata[selected.internal_id] = metadata
        return metadata

    def status(self, ref: TorrentHandleRef | None = None) -> DownloadProgress:
        selected = self._ref(ref)
        handle = self._handles.get(selected.internal_id)
        if handle is None:
            metadata = self._metadata.get(selected.internal_id)
            if metadata is not None:
                return DownloadProgress(
                    progress=1.0,
                    downloaded_bytes=metadata.total_size,
                    total_bytes=metadata.total_size,
                    download_rate=0,
                    upload_rate=0,
                    peers=0,
                    seeds=0,
                    connections=0,
                    state=TorrentState.COMPLETED,
                )
            return DownloadProgress(0.0, 0, 0, 0, 0, 0, 0, 0, TorrentState.INITIALIZING)
        status = handle.status()
        return progress_from_status(status, self.get_metadata(selected) is not None)

    def get_progress(self, ref: TorrentHandleRef | None = None) -> DownloadProgress:
        return self.status(ref)

    def enable_payload_download(self, ref: TorrentHandleRef | None = None) -> None:
        selected = self._ref(ref)
        internal_id = selected.internal_id
        if internal_id in self._payload_enabled:
            return
        handle = self._handles.get(internal_id)
        if handle is None:
            raise TorrentEngineError("torrent handle is not available")
        metadata = self.get_metadata(selected)
        if metadata is None:
            raise MetadataUnavailableError("torrent metadata has not arrived")
        ensure_disk_space(self._outputs[internal_id], metadata.total_size)
        handle.unset_flags(lt.torrent_flags.upload_mode)
        self._payload_enabled.add(internal_id)
        self._logger.info(
            "torrent payload download started job_id=%s", self._owners.get(internal_id)
        )

    def is_complete(self, ref: TorrentHandleRef | None = None) -> bool:
        selected = self._ref(ref)
        handle = self._handles.get(selected.internal_id)
        if handle is None:
            return selected.internal_id in self._metadata
        status = handle.status()
        return bool(
            status.is_finished
            or status.is_seeding
            or status.total_wanted_done >= status.total_wanted > 0
        )

    def remove(self, ref: TorrentHandleRef) -> None:
        self._discard_ref(ref)

    def all_handles(self) -> tuple[TorrentHandleRef, ...]:
        return tuple(TorrentHandleRef(identifier) for identifier in self._handles)

    def process_alerts(self) -> list[EngineEvent]:
        if self._session is None:
            return []
        events: list[EngineEvent] = []
        for alert in self._session.pop_alerts():
            classified = classify_alert(alert)
            if classified is None:
                continue
            ref = self._ref_for_alert(alert)
            job_id = self._owners.get(ref.internal_id) if ref is not None else None
            event = EngineEvent.now(*classified, handle_ref=ref, job_id=job_id)
            events.append(event)
            if classified[0] is EngineEventType.ALERTS_DROPPED:
                self._logger.info("job_id=%s %s", job_id or "session", classified[2])
            elif classified[0] in {
                EngineEventType.TRACKER_WARNING,
                EngineEventType.TRACKER_ERROR,
            }:
                # The daemon owns per-job warning deduplication.  Keep every
                # alert available to it while avoiding repeated warning-level
                # log lines for a noisy tracker; repeats are logged there at
                # debug level.
                self._logger.debug("job_id=%s %s", job_id or "session", classified[2])
            elif classified[1] in {EventSeverity.WARNING, EventSeverity.FATAL}:
                self._logger.warning("job_id=%s %s", job_id or "session", classified[2])
            elif classified[1] is EventSeverity.INFO:
                self._logger.info("job_id=%s %s", job_id or "session", classified[2])
            else:
                self._logger.debug("job_id=%s %s", job_id or "session", classified[2])
        return events

    def apply_settings(self, settings: TorrentSettings) -> None:
        self.settings = settings
        if self._session is not None:
            apply_session_settings(self._session, settings)

    def configure_session_connection_limit(self, maximum: int) -> None:
        if self._session is not None:
            self._session.apply_settings({"connections_limit": maximum})

    def configure_session_listen_port(self, port: int) -> None:
        self.settings = replace(
            self.settings,
            listen_port_start=port,
            listen_port_end=min(port + 10, 65535),
        )
        if self._session is not None:
            self._session.apply_settings(
                {
                    "listen_interfaces": f"0.0.0.0:{port},[::]:{port}",
                    "listen_system_port_fallback": True,
                    "max_retry_port_bind": min(10, 65535 - port),
                }
            )

    def _ref_for_alert(self, alert: Any) -> TorrentHandleRef | None:
        raw = getattr(alert, "handle", None)
        if callable(raw):
            with suppress(Exception):
                raw = raw()
        if raw is None:
            return None
        for identifier, handle in self._handles.items():
            try:
                if raw is handle or raw == handle:
                    return TorrentHandleRef(identifier)
            except Exception:
                continue
        return None

    def _discard_ref(self, ref: TorrentHandleRef) -> None:
        identifier = ref.internal_id
        handle = self._handles.get(identifier)
        if handle is not None and self._session is None:
            # Do not drop a mapping when the session disappeared underneath
            # us.  The caller must observe cleanup failure and treat the
            # daemon/session as unhealthy instead of orphaning a live handle.
            raise TorrentEngineError("unable to remove torrent handle: session is unavailable")
        if handle is not None and self._session is not None:
            # Pausing is best effort, but removal itself must be observable so
            # callers cannot release an active slot while libtorrent still
            # owns an untracked handle.
            with suppress(Exception):
                handle.pause()
            try:
                removed = cast(Any, self._session).remove_torrent(handle)
                # libtorrent currently returns None on success, while test
                # doubles and future bindings may return an explicit boolean.
                if removed is False:
                    raise RuntimeError("libtorrent refused to remove torrent handle")
            except Exception as exc:
                raise TorrentEngineError(f"unable to remove torrent handle: {exc}") from exc
        self._clear_ref(identifier, ref)

    def _clear_ref(self, identifier: str, ref: TorrentHandleRef | None = None) -> None:
        self._handles.pop(identifier, None)
        self._owners.pop(identifier, None)
        self._metadata.pop(identifier, None)
        self._outputs.pop(identifier, None)
        self._payload_enabled.discard(identifier)
        if ref is not None and self._default_ref == ref:
            self._default_ref = None

    def _log_discovery_configuration(
        self, job_id: str | None, settings: TorrentSettings | None = None
    ) -> None:
        effective = settings or self.settings
        self._logger.debug(
            "job_id=%s discovery configured: dht=%s pex=%s lsd=%s upnp=%s natpmp=%s",
            job_id or "session",
            effective.enable_dht,
            effective.enable_pex,
            effective.enable_lsd,
            effective.enable_upnp,
            effective.enable_natpmp,
        )

    def stop_active_torrent(self) -> None:
        if self._default_ref is not None:
            self.remove(self._default_ref)

    def shutdown(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        for ref in list(self.all_handles()):
            try:
                self.remove(ref)
            except TorrentEngineError as exc:
                # The session is about to be closed.  Record the failure, then
                # clear the local mapping after the session shutdown so no
                # stale references survive process teardown.
                self._logger.error("unable to remove torrent handle %s: %s", ref.internal_id, exc)
        if self._session is not None:
            session = self._session
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", DeprecationWarning)
                    session.stop_dht()
                    session.stop_lsd()
                    session.stop_natpmp()
                    session.stop_upnp()
            except Exception as exc:
                self._logger.debug("session shutdown warning: %s", exc)
            self._session = None
            for identifier in list(self._handles):
                self._clear_ref(identifier)
        self._logger.info("Torrent session stopped")
