from __future__ import annotations

import logging
import warnings
from contextlib import suppress
from pathlib import Path
from typing import Any

import libtorrent as lt

from torrent_cli.engine.alerts import (
    EventSeverity,
    classify_alert,
)
from torrent_cli.engine.session import create_session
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


class TorrentEngine:
    """Application-facing wrapper around one libtorrent session."""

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
        self._handle: Any | None = None
        self._metadata: TorrentMetadata | None = None
        self._output_directory: Path | None = None
        self._metadata_only = False
        self._payload_enabled = False
        self._stopped = False
        if persistent:
            self._session = create_session(settings)

    def start(
        self,
        source: TorrentSource,
        output_directory: Path,
        metadata_only: bool = False,
    ) -> None:
        if self._stopped:
            raise TorrentEngineError("torrent engine has been shut down")
        if self._handle is not None:
            raise TorrentEngineError("torrent engine already has an active torrent")
        self._metadata = None
        self._output_directory = resolve_output_directory(output_directory)
        self._metadata_only = metadata_only
        if source.type is TorrentSourceType.FILE:
            self._start_file(Path(source.value))
        elif source.type is TorrentSourceType.MAGNET:
            self._start_magnet(str(source.value))
        else:
            raise TorrentEngineError(f"unsupported source type: {source.type}")

    def apply_settings(self, settings: TorrentSettings) -> None:
        """Apply per-job settings without replacing the long-lived session."""

        self.settings = settings
        if self._session is not None:
            from torrent_cli.engine.session import apply_session_settings

            apply_session_settings(self._session, settings)

    def _start_file(self, path: Path) -> None:
        try:
            params = lt.load_torrent_file(str(path))
            torrent = params.ti
            self._metadata = metadata_from_info(torrent)
        except InsufficientDiskSpaceError:
            raise
        except Exception as exc:
            raise InvalidTorrentError(f"unable to load torrent metadata: {exc}") from exc
        if self._metadata_only:
            return
        assert self._output_directory is not None
        ensure_disk_space(self._output_directory, self._metadata.total_size)
        params.save_path = str(self._output_directory)
        _set_common_params(params, self.settings)
        params.flags &= ~lt.torrent_flags.paused
        try:
            if self._session is None:
                self._session = create_session(self.settings)
            self._handle = self._session.add_torrent(params)
            self._payload_enabled = True
            self._log_discovery_configuration()
            self._logger.info("Torrent session initialized")
        except Exception as exc:
            self.stop_active_torrent()
            raise TorrentEngineError(f"unable to start torrent session: {exc}") from exc

    def _start_magnet(self, magnet: str) -> None:
        try:
            params = lt.parse_magnet_uri(magnet)
        except Exception as exc:
            raise InvalidMagnetError(f"unable to parse magnet URI: {exc}") from exc
        assert self._output_directory is not None
        params.save_path = str(self._output_directory)
        _set_common_params(params, self.settings)
        params.flags |= lt.torrent_flags.upload_mode
        params.flags &= ~(lt.torrent_flags.auto_managed | lt.torrent_flags.paused)
        if not self.settings.enable_dht:
            params.flags |= lt.torrent_flags.disable_dht
        if not self.settings.enable_lsd:
            params.flags |= lt.torrent_flags.disable_lsd
        try:
            if self._session is None:
                self._session = create_session(self.settings)
            self._handle = self._session.add_torrent(params)
            self._log_discovery_configuration()
            self._logger.info("Torrent session initialized; waiting for metadata")
        except Exception as exc:
            self.stop_active_torrent()
            raise TorrentEngineError(f"unable to start magnet session: {exc}") from exc

    def enable_payload_download(self) -> None:
        if self._handle is None:
            if self._metadata_only:
                return
            raise TorrentEngineError("torrent handle is not available")
        if self._payload_enabled:
            return
        metadata = self.get_metadata()
        if metadata is None:
            raise MetadataUnavailableError("torrent metadata has not arrived")
        assert self._output_directory is not None
        ensure_disk_space(self._output_directory, metadata.total_size)
        self._handle.unset_flags(lt.torrent_flags.upload_mode)
        self._payload_enabled = True
        self._logger.info("Torrent payload download started")

    def get_metadata(self) -> TorrentMetadata | None:
        if self._metadata is not None:
            return self._metadata
        if self._handle is None:
            return None
        torrent = self._handle.torrent_file()
        if torrent is None:
            return None
        try:
            self._metadata = metadata_from_info(torrent)
        except TorrentEngineError:
            return None
        return self._metadata

    def get_progress(self) -> DownloadProgress:
        if self._handle is None:
            if self._metadata is not None:
                return DownloadProgress(
                    progress=1.0,
                    downloaded_bytes=self._metadata.total_size,
                    total_bytes=self._metadata.total_size,
                    download_rate=0,
                    upload_rate=0,
                    peers=0,
                    seeds=0,
                    connections=0,
                    state=TorrentState.COMPLETED,
                )
            return DownloadProgress(0.0, 0, 0, 0, 0, 0, 0, 0, TorrentState.INITIALIZING)
        status = self._handle.status()
        return progress_from_status(status, self.get_metadata() is not None)

    def process_alerts(self) -> list[EngineEvent]:
        if self._session is None:
            return []
        events: list[EngineEvent] = []
        for alert in self._session.pop_alerts():
            classified = classify_alert(alert)
            if classified is not None:
                event = EngineEvent.now(*classified)
                events.append(event)
                if classified[0] is EngineEventType.ALERTS_DROPPED:
                    # Keep noisy libtorrent queue diagnostics in the log without
                    # interrupting the single Rich live status view.
                    self._logger.info(classified[2])
                elif classified[1] in {EventSeverity.WARNING, EventSeverity.FATAL}:
                    self._logger.warning(classified[2])
                elif classified[1] is EventSeverity.INFO:
                    self._logger.info(classified[2])
                else:
                    self._logger.debug(classified[2])
        return events

    def _log_discovery_configuration(self) -> None:
        self._logger.debug(
            "discovery configured: dht=%s pex=%s lsd=%s upnp=%s natpmp=%s",
            self.settings.enable_dht,
            self.settings.enable_pex,
            self.settings.enable_lsd,
            self.settings.enable_upnp,
            self.settings.enable_natpmp,
        )

    def is_complete(self) -> bool:
        if self._handle is None:
            return self._metadata_only and self._metadata is not None
        status = self._handle.status()
        return bool(
            status.is_finished
            or status.is_seeding
            or status.total_wanted_done >= status.total_wanted > 0
        )

    def shutdown(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self.stop_active_torrent()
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
        self._logger.info("Torrent session stopped")

    def stop_active_torrent(self) -> None:
        """Stop the active handle while retaining the daemon's session."""

        handle = self._handle
        session = self._session
        self._handle = None
        self._metadata = None
        self._payload_enabled = False
        if handle is None or session is None:
            return
        with suppress(Exception):
            handle.pause()
        try:
            session.remove_torrent(handle)
        except Exception as exc:
            self._logger.debug("active torrent removal warning: %s", exc)
