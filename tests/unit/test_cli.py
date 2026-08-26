from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from torrent_cli.cli import app
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.jobs import JobRepository

runner = CliRunner()


def test_help_and_version() -> None:
    help_result = runner.invoke(app, ["--help"])
    version_result = runner.invoke(app, ["--version"])
    assert help_result.exit_code == 0
    assert "download" in help_result.stdout
    assert version_result.exit_code == 0
    assert version_result.stdout.strip() == "0.2.0"


def test_invalid_source_exit_code() -> None:
    result = runner.invoke(app, ["download", "missing.torrent", "-o", "downloads"])
    assert result.exit_code == 3
    assert "does not exist" in result.output


def test_keyboard_interrupt_keeps_exit_code_130(monkeypatch) -> None:
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("torrent_cli.cli.run_download", interrupt)
    result = runner.invoke(app, ["download", "source.torrent", "-o", "downloads"])
    assert result.exit_code == 130
    assert "Stopping torrent session." in result.output


def test_invalid_source_is_persisted_as_failed_job() -> None:
    result = runner.invoke(app, ["download", "missing.torrent", "-o", "downloads"])
    assert result.exit_code == 3
    database = Database()
    database.initialize()
    try:
        jobs = JobRepository(database).list(limit=1)
        assert jobs[0].status.value == "failed"
        assert jobs[0].error_code == "INVALID_TORRENT"
    finally:
        database.dispose()


def test_invalid_source_persists_enum_error_code() -> None:
    result = runner.invoke(app, ["download", "missing-again.torrent", "-o", "downloads"])
    assert result.exit_code == 3
    database = Database()
    database.initialize()
    try:
        job = JobRepository(database).list(limit=1)[0]
        from torrent_cli.models.job import JobErrorCode

        assert job.error_code is JobErrorCode.INVALID_TORRENT
    finally:
        database.dispose()


def test_download_existing_payload(
    tiny_torrent: tuple[Path, bytes], tmp_path: Path, monkeypatch
) -> None:
    torrent_path, payload = tiny_torrent
    output = tmp_path / "output"
    output.mkdir()
    (output / "payload.bin").write_bytes(payload)
    monkeypatch.setattr(
        "torrent_cli.commands.download.configure_logging",
        lambda debug: __import__("logging").getLogger("test-cli"),
    )
    result = runner.invoke(app, ["download", str(torrent_path), "-o", str(output)])
    assert result.exit_code == 0, result.stdout
    assert "Download complete" in result.stdout


def test_inspect_file(tiny_torrent: tuple[Path, bytes], tmp_path: Path) -> None:
    torrent_path, _ = tiny_torrent
    result = runner.invoke(app, ["inspect", str(torrent_path)])
    assert result.exit_code == 0, result.stdout
    assert "Files" in result.stdout
    assert not (tmp_path / "torrent-cli-data" / "data" / "torrent.db").exists()
