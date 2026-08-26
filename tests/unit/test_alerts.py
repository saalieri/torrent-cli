import logging

from torrent_cli.engine.alerts import classify_alert, redact_sensitive
from torrent_cli.engine.client import TorrentEngine
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.models.events import EngineEventType, EventSeverity


class tracker_error_alert:
    def message(self) -> str:
        return "tracker https://tracker.example/announce?passkey=secret failed"


class torrent_error_alert:
    def message(self) -> str:
        return "disk write failed"


class metadata_failed_alert:
    def message(self) -> str:
        return "metadata unavailable"


class alerts_dropped_alert:
    def message(self) -> str:
        return "dropped alerts: piece_finished block_finished"


def test_sensitive_values_are_redacted() -> None:
    text = redact_sensitive("magnet:?xt=urn:btih:secret https://tracker.example/a?passkey=x")
    assert "secret" not in text
    assert "<path-redacted>" in text


def test_tracker_userinfo_is_redacted() -> None:
    text = redact_sensitive("udp://tracker-user:tracker-pass@tracker.example:6969/announce")
    assert "tracker-pass" not in text
    assert "tracker.example:6969" in text


def test_tracker_error_is_warning() -> None:
    result = classify_alert(tracker_error_alert())
    assert result is not None
    assert result[0] is EngineEventType.TRACKER_ERROR
    assert result[1] is EventSeverity.WARNING


def test_torrent_error_is_fatal() -> None:
    result = classify_alert(torrent_error_alert())
    assert result is not None
    assert result[0] is EngineEventType.TORRENT_ERROR
    assert result[1] is EventSeverity.FATAL


def test_metadata_failure_is_distinct_and_fatal() -> None:
    result = classify_alert(metadata_failed_alert())
    assert result is not None
    assert result[0] is EngineEventType.METADATA_FAILED
    assert result[1] is EventSeverity.FATAL


def test_dropped_alerts_are_debug_only() -> None:
    result = classify_alert(alerts_dropped_alert())
    assert result is not None
    assert result[0] is EngineEventType.ALERTS_DROPPED
    assert result[1] is EventSeverity.DEBUG


def test_dropped_alerts_are_logged_by_engine_without_console_output(caplog) -> None:
    class Session:
        def pop_alerts(self):
            return [alerts_dropped_alert()]

    caplog.set_level(logging.INFO, logger="test-alerts")
    engine = TorrentEngine(TorrentSettings(), logger_=logging.getLogger("test-alerts"))
    engine._session = Session()
    events = engine.process_alerts()
    assert events[0].kind is EngineEventType.ALERTS_DROPPED
    assert "dropped alerts" in caplog.text
