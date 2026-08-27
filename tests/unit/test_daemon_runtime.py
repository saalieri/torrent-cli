from __future__ import annotations

from uuid import uuid4

from torrent_cli.daemon.app import (
    DaemonRuntime,
    DaemonState,
    Inspection,
    torrent_settings,
)
from torrent_cli.daemon.settings import DaemonSettings
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.ipc.schemas import InspectOperationParams, TorrentSettingsParams
from torrent_cli.models.source import TorrentSource, TorrentSourceType


def test_runtime_state_and_health_serialization() -> None:
    runtime = DaemonRuntime(settings=DaemonSettings(tick_seconds=0.01))
    ping = runtime._handle("system.ping", {})
    assert ping["status"] == "ok"
    assert ping["state"] == "starting"
    status = runtime._handle("system.status", {})
    assert status["state"] == "starting"
    assert status["engine"] == "unavailable"
    runtime._set_state(DaemonState.RUNNING)
    assert runtime.runtime_state.state is DaemonState.RUNNING
    runtime.request_shutdown()
    assert runtime.runtime_state.state is DaemonState.STOPPING


def test_retained_inspection_result_is_idempotent_and_expires(monkeypatch) -> None:
    runtime = DaemonRuntime()
    inspection_id = uuid4()
    runtime.inspection_result = Inspection(
        inspection_id=inspection_id,
        source=TorrentSource(TorrentSourceType.MAGNET, "magnet:?xt=urn:btih:test"),
        settings=TorrentSettings(),
        started=0,
        metadata={"name": "fixture"},
        finished_at=0,
    )
    result = runtime._inspect_get(InspectOperationParams(inspection_id=inspection_id))
    assert result["state"] == "complete"
    assert runtime._inspect_cancel(InspectOperationParams(inspection_id=inspection_id)) == {
        "cancelled": False
    }
    monkeypatch.setattr("torrent_cli.daemon.app.time.monotonic", lambda: 61)
    runtime._expire_inspection_result()
    assert runtime.inspection_result is None


def test_sample_progress_is_best_effort() -> None:
    runtime = DaemonRuntime()

    class BrokenEngine:
        def get_progress(self):
            raise RuntimeError("progress unavailable")

    runtime.engine = BrokenEngine()  # type: ignore[assignment]
    assert runtime._sample_progress() is None


def test_torrent_settings_transport() -> None:
    settings = torrent_settings(
        TorrentSettingsParams(
            download_limit=10,
            upload_limit=20,
            connections=8,
            listen_port=7000,
            metadata_timeout=12,
            no_dht=True,
            no_pex=True,
            no_lsd=True,
        )
    )
    assert settings.listen_port_start == 7000
    assert settings.listen_port_end == 7010
    assert settings.download_limit == 10
    assert not settings.enable_dht and not settings.enable_pex and not settings.enable_lsd
