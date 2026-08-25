from __future__ import annotations

import tempfile
import time
from pathlib import Path

from torrent_cli.config import configure_logging
from torrent_cli.engine.client import TorrentEngine
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.engine.source import parse_torrent_source
from torrent_cli.exceptions.torrent import MetadataUnavailableError, TorrentCliError
from torrent_cli.models.events import EngineEvent, EngineEventType, EventSeverity
from torrent_cli.models.source import TorrentSourceType
from torrent_cli.ui.console import ConsoleUi
from torrent_cli.utils.paths import resolve_output_directory


def make_settings(
    download_limit: int,
    upload_limit: int,
    connections: int,
    listen_port: int,
    metadata_timeout: float,
    no_dht: bool,
    no_pex: bool,
    no_lsd: bool,
) -> TorrentSettings:
    return TorrentSettings(
        listen_port_start=listen_port,
        listen_port_end=min(listen_port + 10, 65535),
        enable_dht=not no_dht,
        enable_pex=not no_pex,
        enable_lsd=not no_lsd,
        max_connections=connections,
        download_limit=download_limit,
        upload_limit=upload_limit,
        metadata_timeout=metadata_timeout,
    )


def _raise_fatal(events: list[EngineEvent], metadata_phase: bool = False) -> None:
    for event in events:
        if event.severity is EventSeverity.FATAL:
            if metadata_phase and event.kind is EngineEventType.METADATA_FAILED:
                raise MetadataUnavailableError(event.message)
            raise TorrentCliError(event.message)


def run_download(
    source_value: str,
    output: Path,
    settings: TorrentSettings,
    debug: bool,
    ui: ConsoleUi | None = None,
) -> None:
    source = parse_torrent_source(source_value)
    output_directory = resolve_output_directory(output)
    logger = configure_logging(debug)
    engine = TorrentEngine(settings, logger)
    view = ui or ConsoleUi()
    source_label = "Magnet URI" if source.type is TorrentSourceType.MAGNET else str(source.value)
    source_type = "Magnet" if source.type is TorrentSourceType.MAGNET else "Torrent File"
    view.startup(source_label, source_type, str(output_directory))
    started = time.monotonic()
    try:
        engine.start(source, output_directory)
        metadata = engine.get_metadata()
        if source.type is TorrentSourceType.MAGNET:
            while metadata is None:
                events = engine.process_alerts()
                for event in events:
                    view.event(event)
                _raise_fatal(events, metadata_phase=True)
                if time.monotonic() - started >= settings.metadata_timeout:
                    raise MetadataUnavailableError("timed out waiting for torrent metadata")
                view.metadata_waiting(time.monotonic() - started, engine.get_progress())
                time.sleep(settings.poll_interval)
                metadata = engine.get_metadata()
            view.stop_live()
            view.metadata(metadata)
            engine.enable_payload_download()
        elif metadata is not None:
            view.metadata(metadata)

        while not engine.is_complete():
            events = engine.process_alerts()
            for event in events:
                view.event(event)
            _raise_fatal(events)
            view.download(engine.get_progress())
            time.sleep(settings.poll_interval)
        progress = engine.get_progress()
        if metadata is not None:
            view.completed(metadata, progress, str(output_directory))
    finally:
        view.stop_live()
        engine.shutdown()


def run_inspect(source_value: str, debug: bool, ui: ConsoleUi | None = None) -> None:
    source = parse_torrent_source(source_value)
    view = ui or ConsoleUi()
    logger = configure_logging(debug)
    settings = TorrentSettings()
    engine = TorrentEngine(settings, logger)
    with tempfile.TemporaryDirectory(prefix="torrent-cli-inspect-") as directory:
        try:
            engine.start(source, Path(directory), metadata_only=True)
            started = time.monotonic()
            metadata = engine.get_metadata()
            while metadata is None:
                events = engine.process_alerts()
                for event in events:
                    view.event(event)
                _raise_fatal(events, metadata_phase=True)
                if time.monotonic() - started >= settings.metadata_timeout:
                    raise MetadataUnavailableError("timed out waiting for torrent metadata")
                view.metadata_waiting(time.monotonic() - started, engine.get_progress())
                time.sleep(settings.poll_interval)
                metadata = engine.get_metadata()
            view.stop_live()
            view.metadata(metadata)
        finally:
            view.stop_live()
            engine.shutdown()
