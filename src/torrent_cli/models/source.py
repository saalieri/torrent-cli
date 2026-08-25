from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class TorrentSourceType(StrEnum):
    FILE = "file"
    MAGNET = "magnet"


@dataclass(frozen=True)
class TorrentSource:
    type: TorrentSourceType
    value: str | Path
