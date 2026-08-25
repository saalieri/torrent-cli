from dataclasses import dataclass
from enum import StrEnum


class TorrentState(StrEnum):
    INITIALIZING = "initializing"
    FETCHING_METADATA = "fetching_metadata"
    CHECKING = "checking"
    DOWNLOADING = "downloading"
    SEEDING = "seeding"
    COMPLETED = "completed"
    ERROR = "error"
    STOPPED = "stopped"


@dataclass(frozen=True)
class DownloadProgress:
    progress: float
    downloaded_bytes: int
    total_bytes: int
    download_rate: int
    upload_rate: int
    peers: int
    seeds: int
    connections: int
    state: TorrentState

    @property
    def remaining_bytes(self) -> int:
        return max(self.total_bytes - self.downloaded_bytes, 0)
