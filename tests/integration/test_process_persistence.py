from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

_JOB_ID = re.compile(r"Job ID\s+([0-9a-f-]{36})", re.IGNORECASE)


def test_job_survives_cli_process_restart(tiny_torrent: tuple[Path, bytes], tmp_path: Path) -> None:
    torrent_path, payload = tiny_torrent
    state = tmp_path / "state"
    output = tmp_path / "output"
    output.mkdir()
    (output / "payload.bin").write_bytes(payload)
    environment = os.environ.copy()
    environment["TORRENT_CLI_DATA_DIR"] = str(state)
    root = Path(__file__).parents[2]

    try:
        download = subprocess.run(
            [
                sys.executable,
                "-u",
                "-m",
                "torrent_cli",
                "download",
                str(torrent_path),
                "-o",
                str(output),
            ],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        assert download.returncode == 0, download.stdout + download.stderr
        match = _JOB_ID.search(download.stdout)
        assert match is not None
        job_id = match.group(1)

        deadline = time.monotonic() + 30
        payload_json: dict[str, object] | None = None
        while time.monotonic() < deadline:
            status = subprocess.run(
                [sys.executable, "-u", "-m", "torrent_cli", "status", job_id, "--json", "--events"],
                cwd=root,
                env=environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
            assert status.returncode == 0, status.stdout + status.stderr
            payload_json = json.loads(status.stdout)
            if payload_json["status"] == "completed":
                break
            time.sleep(0.2)
        assert payload_json is not None
        assert payload_json["id"] == job_id
        assert payload_json["status"] == "completed"
        assert any(event["event_type"] == "DOWNLOAD_COMPLETED" for event in payload_json["events"])
    finally:
        subprocess.run(
            [sys.executable, "-u", "-m", "torrent_cli", "daemon", "stop"],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
