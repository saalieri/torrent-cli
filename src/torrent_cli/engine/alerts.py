from __future__ import annotations

import re
from typing import Any

from torrent_cli.models.events import EngineEventType, EventSeverity

__all__ = ["EngineEventType", "EventSeverity", "classify_alert", "redact_sensitive"]


_MAGNET_RE = re.compile(r"magnet:\?\S+", re.IGNORECASE)
_URL_RE = re.compile(
    r"(?P<scheme>https?|udp|tcp|wss?|ftp)://(?P<authority>[^/?\s]+)(?:[^\s]*)",
    re.IGNORECASE,
)


def redact_sensitive(value: str) -> str:
    value = _MAGNET_RE.sub("<magnet-redacted>", value)

    def replace_url(match: re.Match[str]) -> str:
        authority = match.group("authority").rsplit("@", 1)[-1]
        return f"{match.group('scheme')}://{authority}<path-redacted>"

    return _URL_RE.sub(replace_url, value)


def _message(alert: Any) -> str:
    try:
        return redact_sensitive(str(alert.message()))
    except Exception:
        return str(alert.__class__.__name__)


def classify_alert(alert: Any) -> tuple[EngineEventType, EventSeverity, str] | None:
    name = alert.__class__.__name__
    message = _message(alert)
    if name == "metadata_received_alert":
        return EngineEventType.METADATA_RECEIVED, EventSeverity.INFO, "Metadata received"
    if name == "metadata_failed_alert":
        return EngineEventType.METADATA_FAILED, EventSeverity.FATAL, "Torrent metadata failed"
    if name == "torrent_error_alert":
        return EngineEventType.TORRENT_ERROR, EventSeverity.FATAL, message
    if name in {"tracker_error_alert", "scrape_failed_alert"}:
        return EngineEventType.TRACKER_ERROR, EventSeverity.WARNING, message
    if name == "tracker_warning_alert":
        return EngineEventType.TRACKER_WARNING, EventSeverity.WARNING, message
    if name in {"portmap_error_alert", "lsd_error_alert", "udp_error_alert"}:
        return EngineEventType.WARNING, EventSeverity.WARNING, message
    if name in {"peer_connect_alert", "incoming_connection_alert"}:
        return EngineEventType.PEER_DISCOVERED, EventSeverity.DEBUG, message
    if name == "torrent_finished_alert":
        return EngineEventType.DOWNLOAD_COMPLETED, EventSeverity.INFO, "Download completed"
    if name == "alerts_dropped_alert":
        return EngineEventType.ALERTS_DROPPED, EventSeverity.DEBUG, message
    if name == "listen_failed_alert":
        return EngineEventType.WARNING, EventSeverity.WARNING, message
    if name in {"torrent_added_alert", "add_torrent_alert"}:
        return EngineEventType.TORRENT_ADDED, EventSeverity.INFO, "Torrent added"
    if name == "state_changed_alert":
        return EngineEventType.DEBUG, EventSeverity.DEBUG, message
    if name.endswith("_alert"):
        return EngineEventType.DEBUG, EventSeverity.DEBUG, message
    return None
