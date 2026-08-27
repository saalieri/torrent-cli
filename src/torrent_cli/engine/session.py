from __future__ import annotations

from typing import Any, cast

import libtorrent as lt

from torrent_cli.engine.settings import TorrentSettings


def alert_mask() -> int:
    category = lt.alert.category_t
    return (
        category.error_notification
        | category.status_notification
        | category.tracker_notification
        | category.connect_notification
        | category.peer_notification
        | category.port_mapping_notification
        | category.dht_notification
        | category.session_log_notification
        | category.storage_notification
        | category.progress_notification
    )


def create_session(settings: TorrentSettings) -> lt.session:
    listen_port = settings.listen_port_start
    session_settings: dict[str, Any] = {
        "listen_interfaces": f"0.0.0.0:{listen_port},[::]:{listen_port}",
        "listen_system_port_fallback": True,
        "max_retry_port_bind": settings.listen_port_end - settings.listen_port_start,
        "enable_dht": settings.enable_dht,
        "enable_lsd": settings.enable_lsd,
        "enable_upnp": settings.enable_upnp,
        "enable_natpmp": settings.enable_natpmp,
        "connections_limit": settings.max_connections,
        "download_rate_limit": settings.download_limit,
        "upload_rate_limit": settings.upload_limit,
        "alert_mask": alert_mask(),
    }
    session_constructor = cast(Any, lt.session)
    session = cast(lt.session, session_constructor(session_settings))
    return session


def apply_session_settings(session: lt.session, settings: TorrentSettings) -> None:
    session.apply_settings(
        {
            "listen_interfaces": (
                f"0.0.0.0:{settings.listen_port_start},[::]:{settings.listen_port_start}"
            ),
            "listen_system_port_fallback": True,
            "max_retry_port_bind": max(0, settings.listen_port_end - settings.listen_port_start),
            "connections_limit": settings.max_connections,
            "download_rate_limit": settings.download_limit,
            "upload_rate_limit": settings.upload_limit,
            "enable_dht": settings.enable_dht,
            "enable_lsd": settings.enable_lsd,
            "enable_upnp": settings.enable_upnp,
            "enable_natpmp": settings.enable_natpmp,
        }
    )
