from __future__ import annotations

import time
from pathlib import Path

import libtorrent as lt

from torrent_cli.commands.add import run_add
from torrent_cli.config import configure_logging
from torrent_cli.engine.client import metadata_from_info
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.engine.source import parse_torrent_source
from torrent_cli.exceptions.torrent import InvalidTorrentError, MetadataUnavailableError
from torrent_cli.models.source import TorrentSourceType
from torrent_cli.models.torrent import InfoHashes, TorrentMetadata
from torrent_cli.ui.console import ConsoleUi


def make_settings(
    download_limit: int,
    upload_limit: int,
    connections: int,
    listen_port: int | None,
    metadata_timeout: float,
    no_dht: bool,
    no_pex: bool,
    no_lsd: bool,
) -> TorrentSettings:
    return TorrentSettings(
        listen_port_start=listen_port or 6881,
        listen_port_end=min((listen_port or 6881) + 10, 65535),
        enable_dht=not no_dht,
        enable_pex=not no_pex,
        enable_lsd=not no_lsd,
        max_connections=connections,
        download_limit=download_limit,
        upload_limit=upload_limit,
        metadata_timeout=metadata_timeout,
        requested_listen_port=listen_port,
    )


def run_download(
    source_value: str,
    output: Path,
    settings: TorrentSettings,
    debug: bool,
    ui: ConsoleUi | None = None,
    json_output: bool = False,
) -> None:
    del ui
    configure_logging(debug)
    run_add(source_value, output, settings, debug, json_output)


def run_inspect(source_value: str, debug: bool, ui: ConsoleUi | None = None) -> None:
    source = parse_torrent_source(source_value)
    view = ui or ConsoleUi()
    logger = configure_logging(debug)
    settings = TorrentSettings()
    if source.type is TorrentSourceType.FILE:
        try:
            metadata = metadata_from_info(lt.load_torrent_file(str(source.value)).ti)
        except Exception as exc:
            raise InvalidTorrentError(f"unable to load torrent metadata: {exc}") from exc
        view.metadata(metadata)
        return

    from torrent_cli.daemon.launcher import DaemonLauncher
    from torrent_cli.ipc.client import IpcClient

    DaemonLauncher().start()
    result = IpcClient().request(
        "metadata.inspect.start",
        {
            "source_type": "magnet",
            "source_value": str(source.value),
            "settings": {"debug": debug},
        },
    )
    inspection_id = result["inspection_id"]
    started = time.monotonic()
    try:
        while True:
            result = IpcClient().request("metadata.inspect.get", {"inspection_id": inspection_id})
            if result.get("state") == "complete":
                raw = result["metadata"]
                view.metadata(
                    TorrentMetadata(
                        name=raw["name"],
                        total_size=raw["total_size"],
                        file_count=raw["file_count"],
                        piece_count=raw["piece_count"],
                        info_hashes=InfoHashes(**raw["info_hashes"]),
                        tracker_count=raw["tracker_count"],
                    )
                )
                return
            if result.get("state") == "failed":
                raise MetadataUnavailableError(result.get("error", "metadata unavailable"))
            if time.monotonic() - started >= settings.metadata_timeout + 5:
                raise MetadataUnavailableError("timed out waiting for torrent metadata")
            time.sleep(settings.poll_interval)
    finally:
        try:
            IpcClient().request("metadata.inspect.cancel", {"inspection_id": inspection_id})
        except Exception:
            logger.debug("unable to cancel metadata inspection", exc_info=True)
