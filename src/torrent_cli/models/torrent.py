from dataclasses import dataclass


@dataclass(frozen=True)
class InfoHashes:
    """The hashes present in a v1, v2, or hybrid torrent."""

    v1: str | None = None
    v2: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("v1", "v2"):
            value = getattr(self, field_name)
            if value is not None:
                normalized = value.strip().lower()
                object.__setattr__(self, field_name, normalized or None)

    @property
    def best(self) -> str | None:
        return self.v1 or self.v2


@dataclass(frozen=True)
class TorrentMetadata:
    name: str
    total_size: int
    file_count: int
    piece_count: int
    info_hashes: InfoHashes
    tracker_count: int = 0

    @property
    def info_hash(self) -> str | None:
        """Return the preferred display hash while retaining v2 information."""

        return self.info_hashes.best
