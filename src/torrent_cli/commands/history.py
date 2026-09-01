from __future__ import annotations

import json

import typer
from rich.console import Console

from torrent_cli.config import get_database_path
from torrent_cli.exceptions.torrent import ConfigurationError
from torrent_cli.ipc.client import IpcClient
from torrent_cli.ipc.errors import DaemonUnavailableError
from torrent_cli.models.job import JobStatus
from torrent_cli.services.job_query import JobQueryService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.ui.jobs import render_jobs
from torrent_cli.utils.job_output import job_from_dict, jobs_json


def _history_status(value: str | None) -> JobStatus | None:
    if value is None:
        return None
    try:
        status = JobStatus(value.lower())
    except ValueError as exc:
        raise ConfigurationError(f"unknown history status: {value}") from exc
    if status not in {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.INTERRUPTED}:
        raise ConfigurationError("history status must be completed, failed, or interrupted")
    return status


def run_history(status: str | None, limit: int, json_output: bool) -> None:
    parsed = _history_status(status)
    offline = False
    try:
        result = IpcClient().request(
            "job.list",
            {
                "status": parsed.value if parsed else None,
                "limit": limit,
                "terminal_only": True,
            },
        )
        jobs = [job_from_dict(item) for item in result.get("jobs", [])]
    except DaemonUnavailableError:
        offline = True
        path = get_database_path()
        if not path.exists():
            jobs = []
        else:
            database = Database(path, read_only=True)
            try:
                database.health_check()
                jobs = JobQueryService(
                    JobRepository(database), EventRepository(database)
                ).list_history(parsed, limit)
            finally:
                database.dispose()
    if offline:
        typer.echo("Daemon offline; showing persisted state.", err=True)
    if json_output:
        typer.echo(json.dumps(json.loads(jobs_json(jobs)), indent=2))
    else:
        render_jobs(Console(), jobs, title="Download History")
