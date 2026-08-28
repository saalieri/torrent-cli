from __future__ import annotations

import json
from dataclasses import replace
from io import StringIO
from pathlib import Path

from rich.console import Console
from typer.testing import CliRunner

from torrent_cli.cli import app
from torrent_cli.models.job import JobEventType, JobStatus
from torrent_cli.services.job_lifecycle import JobLifecycleService
from torrent_cli.services.job_service import JobService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.ui.jobs import render_jobs, render_status
from torrent_cli.utils.job_sources import prepare_job_submission


def test_jobs_and_status_json(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TORRENT_CLI_DATA_DIR", str(tmp_path / "app-data"))
    database = Database()
    database.initialize()
    try:
        jobs = JobRepository(database)
        job = JobService(jobs).create(
            prepare_job_submission("magnet:?xt=urn:btih:private", tmp_path / "out")
        )
        lifecycle = JobLifecycleService(jobs, EventRepository(database))
        job = lifecycle.transition(job, JobStatus.VALIDATING, JobEventType.VALIDATION_STARTED)
        job = replace(job, name="Example")
        jobs.update_metadata(job.id, _metadata())
    finally:
        database.dispose()

    runner = CliRunner()
    listed = runner.invoke(app, ["jobs", "--json"])
    assert listed.exit_code == 0, listed.output
    payload = json.loads(listed.stdout)
    assert payload[0]["id"] == job.id
    assert "private" not in listed.stdout
    assert "source_value" not in listed.stdout

    status = runner.invoke(app, ["status", job.id[:10], "--json", "--events"])
    assert status.exit_code == 0, status.output
    status_payload = json.loads(status.stdout)
    assert status_payload["id"] == job.id
    assert status_payload["events"]
    assert "private" not in status.stdout


def test_invalid_status_filter_is_usage_error() -> None:
    result = CliRunner().invoke(app, ["jobs", "--status", "not-a-status"])
    assert result.exit_code == 2
    assert "unknown job status" in result.output


def test_unknown_total_is_not_reported_as_metadata_fetch_for_other_states(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("TORRENT_CLI_DATA_DIR", str(tmp_path / "app-data"))
    database = Database()
    database.initialize()
    try:
        job = JobService(JobRepository(database)).create(
            prepare_job_submission("magnet:?xt=urn:btih:pending", tmp_path / "out")
        )
        lifecycle = JobLifecycleService(JobRepository(database), EventRepository(database))
        job = lifecycle.transition(job, JobStatus.VALIDATING, JobEventType.VALIDATION_STARTED)
    finally:
        database.dispose()

    output = StringIO()
    console = Console(file=output, force_terminal=False)
    render_jobs(console, [job])
    render_status(console, job)
    assert "Fetching metadata" not in output.getvalue()
    assert " / -" in output.getvalue()


def test_history_filters_terminal_jobs_and_uses_persisted_offline_state(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("TORRENT_CLI_DATA_DIR", str(tmp_path / "app-data"))
    database = Database()
    database.initialize()
    try:
        jobs = JobRepository(database)
        events = EventRepository(database)
        job = JobService(jobs).create(prepare_job_submission("sample.torrent", tmp_path / "out"))
        lifecycle = JobLifecycleService(jobs, events)
        job = lifecycle.transition(job, JobStatus.VALIDATING, JobEventType.VALIDATION_STARTED)
        job = lifecycle.transition(job, JobStatus.DOWNLOADING, JobEventType.DOWNLOAD_STARTED)
        lifecycle.complete(job, None)  # type: ignore[arg-type]
    finally:
        database.dispose()
    result = CliRunner().invoke(app, ["history", "--status", "completed", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)[0]["status"] == "completed"


def _metadata():
    from torrent_cli.models.torrent import InfoHashes, TorrentMetadata

    return TorrentMetadata("Example", 100, 1, 1, InfoHashes(v1="a" * 40))
