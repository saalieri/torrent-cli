from __future__ import annotations

from typing import Any

from torrent_cli.models.progress import DownloadProgress, TorrentState


def normalize_state(status: Any, has_metadata: bool) -> TorrentState:
    if status.error:
        return TorrentState.ERROR
    state_name = str(status.state)
    if status.is_seeding or status.is_finished:
        return TorrentState.COMPLETED
    if not has_metadata or state_name == "downloading_metadata":
        return TorrentState.FETCHING_METADATA
    if "checking" in state_name:
        return TorrentState.CHECKING
    if state_name == "downloading":
        return TorrentState.DOWNLOADING
    if state_name == "seeding":
        return TorrentState.SEEDING
    return TorrentState.INITIALIZING


def progress_from_status(status: Any, has_metadata: bool) -> DownloadProgress:
    total = max(int(status.total_wanted), 0)
    done = max(int(status.total_wanted_done), 0)
    progress = float(status.progress) if total else 0.0
    if total:
        progress = max(0.0, min(done / total, 1.0))
    return DownloadProgress(
        progress=progress,
        downloaded_bytes=done,
        total_bytes=total,
        download_rate=max(int(status.download_payload_rate), 0),
        upload_rate=max(int(status.upload_payload_rate), 0),
        peers=max(int(status.num_peers), 0),
        seeds=max(int(status.num_seeds), 0),
        connections=max(int(status.num_connections), 0),
        state=normalize_state(status, has_metadata),
    )
