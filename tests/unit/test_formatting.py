from torrent_cli.utils.formatting import (
    calculate_eta,
    format_bytes,
    format_duration,
    format_percentage,
    format_rate,
)


def test_format_bytes_and_rate() -> None:
    assert format_bytes(0) == "0 B"
    assert format_bytes(1024 * 1024) == "1.0 MiB"
    assert format_rate(1024) == "1.0 KiB/s"


def test_format_duration_and_percentage() -> None:
    assert format_duration(65) == "1m 05s"
    assert format_duration(None) == "calculating..."
    assert format_percentage(0.4238) == "42.38%"


def test_eta_handles_stall() -> None:
    assert calculate_eta(100, 0) is None
    assert calculate_eta(0, 0) == 0.0
    assert calculate_eta(100, 20) == 5.0
