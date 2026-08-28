from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from torrent_cli.commands.history import _history_status
from torrent_cli.commands.watch import _disconnected, _render
from torrent_cli.daemon.app import DaemonRuntime, _metadata_dict, _source_fingerprint
from torrent_cli.daemon.settings import DaemonSettings
from torrent_cli.downloads import (
    ActiveDownloadRegistry,
    ActiveTorrentRuntime,
    DownloadConcurrencySettings,
    TorrentIdentity,
)
from torrent_cli.engine.client import TorrentEngine
from torrent_cli.engine.handles import TorrentHandleRef
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.engine.source import parse_torrent_source
from torrent_cli.exceptions.torrent import ConfigurationError, TorrentEngineError
from torrent_cli.ipc.endpoint import read_endpoint
from torrent_cli.ipc.errors import InvalidIpcResponseError, ProtocolMismatchError
from torrent_cli.ipc.protocol import (
    build_request,
    decode_request,
    encode_request,
)
from torrent_cli.ipc.schemas import (
    DashboardSnapshotResult,
    InspectionResult,
    IpcErrorResponse,
    JobListParams,
    PingResult,
    ShutdownResult,
)
from torrent_cli.models.events import EngineEvent, EngineEventType, EventSeverity
from torrent_cli.models.progress import DownloadProgress, TorrentState
from torrent_cli.models.source import TorrentSourceType
from torrent_cli.utils.formatting import format_rate


def _runtime(job_id: str) -> ActiveTorrentRuntime:
    return ActiveTorrentRuntime(
        job_id=job_id,
        source_value="fixture.torrent",
        source_type=TorrentSourceType.FILE,
        output_path=Path("downloads"),
        settings=TorrentSettings(),
    )


def test_concurrency_settings_and_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    assert DownloadConcurrencySettings().max_active_downloads == 3
    with pytest.raises(ValueError):
        DownloadConcurrencySettings(0)
    monkeypatch.setenv("TORRENT_CLI_MAX_ACTIVE_DOWNLOADS", "7")
    assert DaemonSettings.from_environment().max_active_downloads == 7
    monkeypatch.setenv("TORRENT_CLI_MAX_ACTIVE_DOWNLOADS", "bad")
    with pytest.raises(ValueError):
        DaemonSettings.from_environment()


def test_registry_enforces_unique_handles_and_normalizes_hashes() -> None:
    registry = ActiveDownloadRegistry(2)
    first = _runtime("first")
    second = _runtime("second")
    registry.add(first)
    registry.add(second)
    handle = TorrentHandleRef("same")
    registry.set_handle("first", handle)
    with pytest.raises(ValueError, match="already owned"):
        registry.set_handle("second", handle)
    assert TorrentIdentity(" ABC ").info_hash_v1 == "abc"


def test_snapshot_eta_and_checking_display() -> None:
    from torrent_cli.downloads.models import ActiveDownloadSnapshot
    from torrent_cli.models.job import JobStatus

    snapshot = ActiveDownloadSnapshot.from_progress(
        "job",
        "name",
        JobStatus.DOWNLOADING,
        DownloadProgress(0.5, 50, 100, 10, 0, 2, 1, 2, TorrentState.CHECKING),
        123,
    )
    assert snapshot.eta_seconds == 5
    assert snapshot.display_state == "checking"


def test_strict_ipc_bounds_and_dashboard_result() -> None:
    with pytest.raises(ValidationError):
        IpcErrorResponse(code="x", message="x", details={str(i): i for i in range(33)})
    with pytest.raises(ValidationError):
        PingResult(
            status="ok",
            state="running",
            instance_id=str(uuid4()),
            daemon_version="0.2.0",
            protocol_version=2,
            pid=1,
            capabilities=["queue"],
        )
    runtime = DaemonRuntime()
    bounded = runtime._error(
        uuid4(), "INTERNAL_ERROR", "failure", details={str(i): i for i in range(40)}
    )
    assert bounded.error is not None and bounded.error.details is None
    dashboard = runtime._handle("dashboard.snapshot", {"completed": 0})
    validated = DashboardSnapshotResult.model_validate(dashboard)
    assert validated.active_count == 0
    dashboard["aggregate"]["download_rate_bps"] = 999
    assert (
        runtime._handle("dashboard.snapshot", {"completed": 0})["aggregate"]["download_rate_bps"]
        == 0
    )
    with pytest.raises(ValidationError):
        JobListParams(status="created", terminal_only=True)
    shutdown = ShutdownResult(status="shutdown accepted", active_job_ids=[str(uuid4())])
    assert len(shutdown.active_job_ids) == 1
    with pytest.raises(ValidationError):
        ShutdownResult(status="shutdown accepted", active_job_ids=["not-a-uuid"])
    with pytest.raises(ValidationError):
        InspectionResult(
            inspection_id=str(uuid4()),
            state="complete",
            metadata={
                "name": "fixture",
                "total_size": 1,
                "file_count": 1,
                "piece_count": 1,
                "info_hashes": {"v1": None, "v2": None},
                "tracker_count": 0,
            },
        )
    runtime = DaemonRuntime()
    runtime.manager.accept(_runtime("shutdown-job"))
    shutdown = runtime._handle("system.shutdown", {})
    assert shutdown["active_job_ids"] == ["shutdown-job"]
    assert runtime._handle("system.shutdown", {})["active_job_ids"] == ["shutdown-job"]


def test_endpoint_protocol_mismatch_is_explicit(tmp_path: Path) -> None:
    path = tmp_path / "daemon.json"
    path.write_text(
        json.dumps(
            {
                "pid": 1,
                "instance_id": str(uuid4()),
                "host": "127.0.0.1",
                "port": 12345,
                "protocol_version": 1,
                "app_version": "0.2.0",
                "started_at": 1,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ProtocolMismatchError):
        read_endpoint(path)


def test_dashboard_render_and_helpers() -> None:
    snapshot = {
        "state": "running",
        "active_count": 0,
        "max_active_downloads": 3,
        "uptime_seconds": 1,
        "aggregate": {"download_rate_bps": 0, "upload_rate_bps": 0, "peer_count": 0},
        "active": [],
        "recent_completed": [],
    }
    rendered = _render(snapshot)
    assert rendered is not None
    assert _disconnected() is not None
    active_snapshot = dict(snapshot)
    active_snapshot["active"] = [
        {
            "id": str(uuid4()),
            "name": "fixture",
            "status": "checking",
            "progress": 0.5,
            "download_rate_bps": 10,
            "peer_count": 1,
            "eta_seconds": 5,
        }
    ]
    active_snapshot["active_count"] = 1
    active_snapshot["aggregate"] = {
        "download_rate_bps": 10,
        "upload_rate_bps": 2,
        "peer_count": 1,
    }
    active_snapshot["recent_completed"] = [
        {"id": str(uuid4()), "name": "done", "wanted_total_bytes": 128}
    ]
    assert _render(active_snapshot) is not None
    assert format_rate(0) == "0 B/s"
    assert _source_fingerprint(TorrentSourceType.MAGNET, "magnet:?xt=urn:btih:a")
    assert _history_status("completed").value == "completed"
    with pytest.raises(ConfigurationError):
        _history_status("downloading")
    assert (
        _metadata_dict(
            type(
                "M",
                (),
                {
                    "name": "fixture",
                    "total_size": 1,
                    "file_count": 1,
                    "piece_count": 1,
                    "info_hashes": type("H", (), {"v1": "a", "v2": None})(),
                    "tracker_count": 0,
                },
            )()
        )["name"]
        == "fixture"
    )


def test_watch_render_includes_seed_totals_and_maps_reserved_state() -> None:
    from io import StringIO

    from rich.console import Console

    output = StringIO()
    console = Console(file=output, force_terminal=False)
    snapshot = {
        "state": "running",
        "active_count": 1,
        "max_active_downloads": 3,
        "uptime_seconds": 1,
        "aggregate": {
            "download_rate_bps": 0,
            "upload_rate_bps": 0,
            "peer_count": 0,
            "seed_count": 2,
        },
        "active": [
            {
                "id": str(uuid4()),
                "name": "pending",
                "status": "created",
                "progress": None,
                "download_rate_bps": 0,
                "upload_rate_bps": 0,
                "peer_count": 0,
                "seed_count": 2,
                "eta_seconds": None,
            }
        ],
        "recent_completed": [],
    }
    console.print(_render(snapshot))
    rendered = output.getvalue()
    assert "Seeds" in rendered
    assert "VALIDATING" in rendered

    metadata_snapshot = dict(snapshot)
    metadata_snapshot["active"] = [
        {
            "id": str(uuid4()),
            "name": "pending metadata",
            "status": "metadata",
            "progress": None,
            "download_rate_bps": 0,
            "peer_count": 0,
            "seed_count": 0,
            "eta_seconds": None,
        }
    ]
    metadata_snapshot["active_count"] = 1
    metadata_output = StringIO()
    console = Console(file=metadata_output, force_terminal=False)
    console.print(_render(metadata_snapshot))
    assert "METADATA" in metadata_output.getvalue()


def test_runtime_snapshot_cache_and_database_failure() -> None:
    runtime = DaemonRuntime()
    active = _runtime("job")
    runtime.registry.add(active)
    fallback = runtime._snapshots()
    assert fallback[0].job_id == "job"
    runtime._sync_debug_logging()
    assert runtime._handle("system.status", {})["active_count"] == 1
    runtime._database_failure("forced test failure")
    assert runtime.registry.count() == 0
    runtime._database_failure("second failure")


def test_ipc_request_codec_rejects_bad_and_oversized_frames() -> None:
    request = build_request("system.ping")
    encoded = encode_request(request)
    assert decode_request(encoded).request_id == request.request_id
    with pytest.raises(InvalidIpcResponseError):
        decode_request(b"not-json")
    with pytest.raises(InvalidIpcResponseError):
        encode_request(request, max_bytes=1)
    with pytest.raises(ProtocolMismatchError):
        decode_request(encoded, protocol_version=1)


def test_persistent_engine_owns_multiple_handle_refs(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path
) -> None:
    torrent_path, _ = tiny_torrent
    engine = TorrentEngine(TorrentSettings(), persistent=True)
    try:
        ref = engine.add(
            job_id="job-1",
            source=parse_torrent_source(str(torrent_path)),
            output_directory=tmp_path / "out",
            settings=TorrentSettings(),
        )
        assert ref in engine.all_handles()
        assert engine.get_metadata(ref) is not None
        assert engine.get_progress(ref).total_bytes >= 0
        engine.process_alerts()
        engine.remove(ref)
        assert not engine.all_handles()
    finally:
        engine.shutdown()


def test_engine_keeps_handle_mapping_when_removal_fails() -> None:
    class BrokenSession:
        def remove_torrent(self, _handle: object) -> None:
            raise RuntimeError("remove failed")

    engine = TorrentEngine.__new__(TorrentEngine)
    engine._session = BrokenSession()  # type: ignore[assignment]
    engine._handles = {"handle": object()}
    engine._owners = {"handle": "job"}
    engine._metadata = {}
    engine._outputs = {}
    engine._payload_enabled = set()
    engine._default_ref = None
    ref = TorrentHandleRef("handle")
    with pytest.raises(TorrentEngineError):
        engine.remove(ref)
    assert ref in engine.all_handles()


def test_engine_add_requires_daemon_owned_session(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path
) -> None:
    torrent_path, _ = tiny_torrent
    engine = TorrentEngine(TorrentSettings())
    with pytest.raises(TorrentEngineError, match="session has not been initialized"):
        engine.add(
            job_id="job",
            source=parse_torrent_source(str(torrent_path)),
            output_directory=tmp_path / "out",
        )


def test_tracker_warning_deduplication_is_bounded_without_eviction() -> None:
    runtime = DaemonRuntime()
    active = _runtime("job")
    runtime.manager.accept(active)
    events = [
        EngineEvent.now(
            EngineEventType.TRACKER_WARNING,
            EventSeverity.WARNING,
            f"tracker warning {index}",
            job_id="job",
        )
        for index in range(65)
    ]
    runtime._process_alerts(events)
    assert len(active.tracker_warnings_seen) == 64
    assert "tracker warning 0" in active.tracker_warnings_seen
