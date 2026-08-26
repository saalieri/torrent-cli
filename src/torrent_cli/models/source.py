from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class TorrentSourceType(StrEnum):
    FILE = "file"
    MAGNET = "magnet"

    @property
    def storage_value(self) -> str:
        return "torrent_file" if self is TorrentSourceType.FILE else self.value


@dataclass(frozen=True)
class TorrentSource:
    type: TorrentSourceType
    value: str | Path
