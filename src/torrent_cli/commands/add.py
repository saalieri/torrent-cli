from __future__ import annotations

import json
import uuid
from pathlib import Path

import typer

from torrent_cli.config import configure_logging
from torrent_cli.daemon.launcher import DaemonLauncher
from torrent_cli.engine.settings import TorrentSettings
from torrent_cli.ipc.client import IpcClient
from torrent_cli.utils.job_sources import prepare_job_submission


def run_add(
    source: str,
    output: Path,
    settings: TorrentSettings,
    debug: bool,
    json_output: bool,
) -> None:
    configure_logging(debug)
    submission = prepare_job_submission(source, output)
    DaemonLauncher().start()
    params: dict[str, object] = {
        "submission_id": str(uuid.uuid4()),
        "source_type": submission.source_type.storage_value,
        "source_value": submission.source_value,
        "output_path": str(submission.output_path),
        "settings": {
            "download_limit": settings.download_limit,
            "upload_limit": settings.upload_limit,
            "connections": settings.max_connections,
            "listen_port": settings.requested_listen_port,
            "metadata_timeout": settings.metadata_timeout,
            "no_dht": not settings.enable_dht,
            "no_pex": not settings.enable_pex,
            "no_lsd": not settings.enable_lsd,
            "debug": debug,
        },
    }
    result = IpcClient().request("job.add", params)
    if json_output:
        typer.echo(json.dumps(result, indent=2))
        return
    typer.echo("Torrent accepted.\n")
    typer.echo(f"Job ID     {result['job_id']}")
    typer.echo(f"Status     {str(result['status']).upper()}")
    typer.echo("Daemon     Running\n")
    typer.echo(f"Use:\n\ntorrent status {result['job_id']}")
