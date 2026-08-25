import pytest

from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.exceptions.torrent import ConfigurationError


@pytest.mark.parametrize(
    "kwargs",
    [
        {"listen_port_start": 0},
        {"listen_port_start": 10, "listen_port_end": 9},
        {"max_connections": 0},
        {"download_limit": -1},
        {"metadata_timeout": 0},
    ],
)
def test_invalid_settings(kwargs: dict[str, object]) -> None:
    with pytest.raises(ConfigurationError):
        TorrentSettings(**kwargs)  # type: ignore[arg-type]
