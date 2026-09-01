from __future__ import annotations

import re
import time
from pathlib import Path

from typer.testing import CliRunner

from torrent_cli.cli import app
from torrent_cli.config import get_database_path
from torrent_cli.models.job import JobErrorCode, JobStatus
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


def _job_id(output: str) -> str:
    match = re.search(r"Job ID\s+([0-9a-f-]{36})", output, re.IGNORECASE)
    assert match is not None, output
    return match.group(1)


def _wait_for_job(job_id: str, expected: JobStatus, timeout: float = 15.0):
    database = Database(get_database_path(), read_only=True)
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = JobRepository(database).get(job_id)
            if job is not None and job.status is expected:
                return job
            time.sleep(0.1)
        job = JobRepository(database).get(job_id)
        assert job is not None
        assert job.status is expected
        return job
    finally:
        database.dispose()


def test_invalid_source_exit_code(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TORRENT_CLI_DATA_DIR", str(tmp_path / "app-data"))
    result = runner.invoke(app, ["download", "missing.torrent", "-o", "downloads"])
    assert result.exit_code == 0, result.output
    job = _wait_for_job(_job_id(result.output), JobStatus.FAILED)
    assert job.error_code is JobErrorCode.INVALID_TORRENT
    runner.invoke(app, ["daemon", "stop"])


def test_keyboard_interrupt_keeps_exit_code_130(monkeypatch) -> None:
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("torrent_cli.cli.run_download", interrupt)
    result = runner.invoke(app, ["download", "source.torrent", "-o", "downloads"])
    assert result.exit_code == 130
    assert "Stopping torrent session." in result.output


def test_invalid_source_is_persisted_as_failed_job(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TORRENT_CLI_DATA_DIR", str(tmp_path / "app-data"))
    result = runner.invoke(app, ["download", "missing.torrent", "-o", "downloads"])
    assert result.exit_code == 0
    job = _wait_for_job(_job_id(result.output), JobStatus.FAILED)
    assert job.error_code is JobErrorCode.INVALID_TORRENT
    runner.invoke(app, ["daemon", "stop"])


def test_invalid_source_persists_enum_error_code(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TORRENT_CLI_DATA_DIR", str(tmp_path / "app-data"))
    result = runner.invoke(app, ["download", "missing-again.torrent", "-o", "downloads"])
    assert result.exit_code == 0
    job = _wait_for_job(_job_id(result.output), JobStatus.FAILED)
    assert job.error_code is JobErrorCode.INVALID_TORRENT
    runner.invoke(app, ["daemon", "stop"])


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
    monkeypatch.setenv("TORRENT_CLI_DATA_DIR", str(tmp_path / "app-data"))
    result = runner.invoke(app, ["download", str(torrent_path), "-o", str(output)])
    assert result.exit_code == 0, result.stdout
    job = _wait_for_job(_job_id(result.output), JobStatus.COMPLETED)
    assert job.wanted_done_bytes == len(payload)
    runner.invoke(app, ["daemon", "stop"])


def test_inspect_file(tiny_torrent: tuple[Path, bytes], tmp_path: Path, monkeypatch) -> None:
    torrent_path, _ = tiny_torrent
    monkeypatch.setenv("TORRENT_CLI_DATA_DIR", str(tmp_path / "app-data"))
    result = runner.invoke(app, ["inspect", str(torrent_path)])
    assert result.exit_code == 0, result.stdout
    assert "Files" in result.stdout
    assert not (tmp_path / "torrent-cli-data" / "data" / "torrent.db").exists()
