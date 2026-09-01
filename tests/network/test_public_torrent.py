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


def _cli(root: Path, state: Path, *args: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["TORRENT_CLI_DATA_DIR"] = str(state)
    return subprocess.run(
        [sys.executable, "-u", "-m", "torrent_cli", *args],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


def _submit(root: Path, state: Path, source: str, output: Path) -> str:
    process = _cli(root, state, "add", source, "-o", str(output), "--json")
    assert process.returncode == 0, process.stdout + process.stderr
    payload = json.loads(process.stdout)
    assert payload["accepted"] is True
    return str(payload["job_id"])


def _wait_for_jobs(root: Path, state: Path, job_ids: list[str]) -> dict[str, dict[str, object]]:
    deadline = time.monotonic() + 60 * 60
    active_seen: set[str] = set()
    latest: dict[str, dict[str, object]] = {}
    while time.monotonic() < deadline:
        for job_id in job_ids:
            process = _cli(root, state, "status", job_id, "--json")
            assert process.returncode == 0, process.stdout + process.stderr
            payload = json.loads(process.stdout)
            latest[job_id] = payload
            if payload["status"] in {"validating", "fetching_metadata", "downloading"}:
                active_seen.add(job_id)
        if all(
            payload["status"] in {"completed", "failed", "interrupted"}
            for payload in latest.values()
        ):
            assert active_seen == set(job_ids), "not all jobs were observed active"
            return latest
        time.sleep(1)
    raise AssertionError("concurrent network jobs exceeded the one-hour timeout")


@pytest.mark.network
def test_concurrent_official_torrents_and_tracker_preserving_magnet(tmp_path: Path) -> None:
    raw_paths = os.environ.get("TORRENT_TEST_FILES", "")
    paths = [Path(item).expanduser().resolve() for item in raw_paths.split(os.pathsep) if item]
    if len(paths) < 3:
        pytest.skip("set TORRENT_TEST_FILES to three official legal .torrent fixtures")
    for path in paths[:3]:
        if not path.is_file():
            pytest.fail(f"TORRENT_TEST_FILES contains a non-file path: {path}")

    root = Path(__file__).parents[2]
    state = tmp_path / "state"
    outputs = [tmp_path / f"download-{index}" for index in range(3)]
    job_ids: list[str] = []
    try:
        # Submit all three before waiting, exercising admission, capacity, and
        # the single daemon/session through the complete CLI → IPC path.
        for path, output in zip(paths[:3], outputs, strict=True):
            job_ids.append(_submit(root, state, str(path), output))
        statuses = _wait_for_jobs(root, state, job_ids)
        assert all(payload["status"] == "completed" for payload in statuses.values())

        magnet_output = tmp_path / "magnet-download"
        magnet_id = _submit(root, state, _magnet_for_file(paths[0]), magnet_output)
        magnet_status = _wait_for_jobs(root, state, [magnet_id])[magnet_id]
        assert magnet_status["status"] == "completed"
        daemon_log = state / "logs" / "daemon.log"
        assert daemon_log.is_file()
        assert "discovery configured" in daemon_log.read_text(encoding="utf-8")

        database = Database(state / "data" / "torrent.db")
        database.initialize()
        try:
            jobs = JobRepository(database)
            events = EventRepository(database)
            for job_id, output in [*zip(job_ids, outputs, strict=True), (magnet_id, magnet_output)]:
                job = jobs.get(job_id)
                assert job is not None and job.status is JobStatus.COMPLETED
                assert job.name and (job.info_hash_v1 or job.info_hash_v2)
                assert job.wanted_total_bytes is not None
                assert job.wanted_done_bytes == job.wanted_total_bytes
                assert output.is_dir()
                assert sum(path.stat().st_size for path in output.rglob("*") if path.is_file()) >= (
                    job.wanted_total_bytes or 0
                )
                event_types = [item.event_type for item in events.list_for_job(job_id)]
                assert JobEventType.JOB_CREATED in event_types
                assert JobEventType.DOWNLOAD_COMPLETED in event_types
                assert JobEventType.DOWNLOAD_STARTED in event_types
            assert _cli(root, state, "history", "--json").returncode == 0
        finally:
            database.dispose()
    finally:
        _cli(root, state, "daemon", "stop")
