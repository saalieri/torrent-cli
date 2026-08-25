from __future__ import annotations

from pathlib import Path

from torrent_cli.exceptions.torrent import ConfigurationError


def validate_nonnegative_int(value: int, label: str) -> int:
    if value < 0:
        raise ConfigurationError(f"{label} cannot be negative")
    return value


def validate_positive_int(value: int, label: str) -> int:
    if value <= 0:
        raise ConfigurationError(f"{label} must be positive")
    return value


def validate_port(value: int) -> int:
    if not 1 <= value <= 65535:
        raise ConfigurationError("listen port must be between 1 and 65535")
    return value


def validate_source_path(value: Path) -> Path:
    if not value.exists():
        raise FileNotFoundError(value)
    if not value.is_file():
        raise ValueError(f"not a regular file: {value}")
    return value
