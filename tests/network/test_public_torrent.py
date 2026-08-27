from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import libtorrent as lt
import pytest

from torrent_cli.models.job import JobEventType, JobStatus
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository


def _magnet_for_file(path: Path) -> str:
    params = lt.load_torrent_file(str(path))
    return lt.make_magnet_uri(params)


def _run_cli_download(
    source: str, output: Path, state: Path, *, debug: bool = False
) -> tuple[str, str]:
    environment = os.environ.copy()
    environment["TORRENT_CLI_DATA_DIR"] = str(state)
    command = [
        sys.executable,
        "-u",
        "-m",
        "torrent_cli",
        "add",
        source,
        "-o",
        str(output),
        "--json",
    ]
    if debug:
        command.append("--debug")
    process = subprocess.run(
        command,
        cwd=Path(__file__).parents[2],
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    accepted = json.loads(process.stdout)
    job_id = str(accepted["job_id"])
    deadline = time.monotonic() + 60 * 60
    active_seen = False
    while time.monotonic() < deadline:
        jobs = subprocess.run(
            [sys.executable, "-u", "-m", "torrent_cli", "jobs", "--json"],
            cwd=Path(__file__).parents[2],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        assert jobs.returncode == 0, jobs.stdout + jobs.stderr
        listed = json.loads(jobs.stdout)
        assert any(job["id"] == job_id for job in listed)
        status = subprocess.run(
            [sys.executable, "-u", "-m", "torrent_cli", "status", job_id, "--json"],
            cwd=Path(__file__).parents[2],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        assert status.returncode == 0, status.stdout + status.stderr
        status_payload = json.loads(status.stdout)
        assert status_payload["id"] == job_id
        active_seen |= status_payload["status"] in {
            "validating",
            "fetching_metadata",
            "downloading",
        }
        if status_payload["status"] in {"completed", "failed", "interrupted"}:
            break
        time.sleep(1)
    else:
        raise AssertionError("download exceeded the one-hour acceptance timeout")
    assert active_seen, "concurrent query never observed an active persisted job"
    return job_id, process.stdout + process.stderr


@pytest.mark.network
def test_official_torrent_and_derived_magnet_download(tmp_path: Path) -> None:
    torrent_value = os.environ.get("TORRENT_TEST_FILE")
    if not torrent_value:
        pytest.skip("set TORRENT_TEST_FILE to an official legal .torrent fixture")
    torrent_path = Path(torrent_value).expanduser().resolve()
    if not torrent_path.is_file():
        pytest.fail(f"TORRENT_TEST_FILE is not a file: {torrent_path}")

    state = tmp_path / "state"
    file_output = tmp_path / "file-download"
    try:
        file_job_id, _ = _run_cli_download(str(torrent_path), file_output, state)
        magnet = _magnet_for_file(torrent_path)
        magnet_output = tmp_path / "magnet-download"
        magnet_job_id, magnet_console = _run_cli_download(magnet, magnet_output, state, debug=True)
        assert "magnet:?" not in magnet_console
        log_text = (state / "logs" / "daemon.log").read_text(encoding="utf-8")
        assert "discovery configured" in log_text

        database = Database(state / "data" / "torrent.db")
        database.initialize()
        try:
            jobs = JobRepository(database)
            events = EventRepository(database)
            for job_id, output in ((file_job_id, file_output), (magnet_job_id, magnet_output)):
                job = jobs.get(job_id)
                assert job is not None
                assert job.status is JobStatus.COMPLETED
                assert job.name
                assert job.wanted_total_bytes is not None
                assert job.wanted_done_bytes == job.wanted_total_bytes
                assert job.completed_at is not None
                assert job.info_hash_v1 or job.info_hash_v2
                assert output.is_dir()
                assert sum(path.stat().st_size for path in output.rglob("*") if path.is_file()) >= (
                    job.wanted_total_bytes or 0
                )
                event_types = [event.event_type for event in events.list_for_job(job_id)]
                assert JobEventType.JOB_CREATED in event_types
                assert JobEventType.DOWNLOAD_COMPLETED in event_types
                assert JobEventType.VALIDATION_STARTED in event_types
                assert JobEventType.DOWNLOAD_STARTED in event_types
            magnet_events = [event.event_type for event in events.list_for_job(magnet_job_id)]
            assert JobEventType.METADATA_FETCH_STARTED in magnet_events
            assert JobEventType.METADATA_RECEIVED in magnet_events
        finally:
            database.dispose()
    finally:
        subprocess.run(
            [sys.executable, "-u", "-m", "torrent_cli", "daemon", "stop"],
            cwd=Path(__file__).parents[2],
            env={**os.environ, "TORRENT_CLI_DATA_DIR": str(state)},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
