from __future__ import annotations

import pytest

from torrent_cli.commands import watch as watch_module
from torrent_cli.ipc.errors import DaemonError, DaemonUnavailableError


def _snapshot() -> dict[str, object]:
    return {
        "daemon_instance_id": "00000000-0000-4000-8000-000000000001",
        "state": "running",
        "active_count": 0,
        "max_active_downloads": 3,
        "uptime_seconds": 1,
        "aggregate": {
            "download_rate_bps": 0,
            "upload_rate_bps": 0,
            "peer_count": 0,
            "seed_count": 0,
        },
        "active": [],
        "recent_completed": [],
    }


def test_watch_reconnects_every_second_after_daemon_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeClient:
        def __init__(self) -> None:
            self.calls: list[float | None] = []

        def request(self, _command: str, _params: dict[str, object], *, timeout=None):
            self.calls.append(timeout)
            if len(self.calls) == 1:
                return _snapshot()
            if len(self.calls) == 2:
                raise DaemonUnavailableError("offline")
            raise KeyboardInterrupt

    class FakeLive:
        def __init__(self, *_args, **_kwargs) -> None:
            self.updates: list[object] = []

        def __enter__(self) -> FakeLive:
            return self

        def __exit__(self, *_args) -> None:
            return None

        def update(self, value: object) -> None:
            self.updates.append(value)

    client = FakeClient()
    live = FakeLive()
    monkeypatch.setattr(watch_module, "IpcClient", lambda: client)
    monkeypatch.setattr(watch_module, "Live", lambda *args, **kwargs: live)
    monkeypatch.setattr(watch_module.time, "sleep", lambda _seconds: None)
    watch_module.run_watch(interval=60.0, completed=0)
    assert client.calls == [None, None, 1.0]
    assert len(live.updates) == 1


def test_watch_initial_unavailability_is_exit_code_ten_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class OfflineClient:
        def request(self, *_args, **_kwargs):
            raise DaemonUnavailableError("offline")

    monkeypatch.setattr(watch_module, "IpcClient", OfflineClient)
    with pytest.raises(DaemonError) as caught:
        watch_module.run_watch()
    assert caught.value.code == "DAEMON_UNAVAILABLE"


def test_watch_keyboard_interrupt_before_connection_is_clean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class InterruptedClient:
        def request(self, *_args, **_kwargs):
            raise KeyboardInterrupt

    monkeypatch.setattr(watch_module, "IpcClient", InterruptedClient)
    watch_module.run_watch()
