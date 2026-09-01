from dataclasses import dataclass

from torrent_cli.exceptions.torrent import ConfigurationError


@dataclass(frozen=True)
class TorrentSettings:
    listen_port_start: int = 6881
    listen_port_end: int = 6891
    enable_dht: bool = True
    enable_pex: bool = True
    enable_lsd: bool = True
    enable_upnp: bool = True
    enable_natpmp: bool = True
    max_connections: int = 250
    download_limit: int = 0
    upload_limit: int = 0
    metadata_timeout: float = 300.0
    poll_interval: float = 1.0
    requested_listen_port: int | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.listen_port_start <= 65535:
            raise ConfigurationError("listen port must be between 1 and 65535")
        if not self.listen_port_start <= self.listen_port_end <= 65535:
            raise ConfigurationError("listen port range is invalid")
        if self.max_connections <= 0:
            raise ConfigurationError("connections must be positive")
        if self.download_limit < 0 or self.upload_limit < 0:
            raise ConfigurationError("rate limits cannot be negative")
        if self.metadata_timeout <= 0:
            raise ConfigurationError("metadata timeout must be positive")
        if self.poll_interval <= 0:
            raise ConfigurationError("poll interval must be positive")
