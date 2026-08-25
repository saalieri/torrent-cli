from __future__ import annotations

import math


def format_bytes(value: int | float) -> str:
    value = max(float(value), 0.0)
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    index = 0
    while value >= 1024 and index < len(units) - 1:
        value /= 1024
        index += 1
    if index == 0:
        return f"{int(value)} {units[index]}"
    return f"{value:.1f} {units[index]}"


def format_rate(value: int | float) -> str:
    return f"{format_bytes(value)}/s"


def format_duration(seconds: float | None) -> str:
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "calculating..."
    total = int(seconds)
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def format_percentage(value: float) -> str:
    return f"{max(0.0, min(value, 1.0)) * 100:.2f}%"


def calculate_eta(remaining_bytes: int, download_rate: int) -> float | None:
    if remaining_bytes <= 0:
        return 0.0
    if download_rate <= 0:
        return None
    return remaining_bytes / download_rate
