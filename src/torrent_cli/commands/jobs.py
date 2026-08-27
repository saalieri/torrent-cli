from __future__ import annotations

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


def parse_status(value: str | None) -> JobStatus | None:
    if value is None:
        return None
    try:
        return JobStatus(value.lower())
    except ValueError as exc:
        raise ValueError(f"unknown job status: {value}") from exc


def run_jobs(status: str | None, limit: int, json_output: bool) -> None:
    try:
        parsed_status = parse_status(status)
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from exc
    offline = False
    try:
        result = IpcClient().request(
            "job.list", {"status": parsed_status.value if parsed_status else None, "limit": limit}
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
                query = JobQueryService(JobRepository(database), EventRepository(database))
                jobs = query.list_jobs(parsed_status, limit)
            finally:
                database.dispose()
    if json_output:
        if offline:
            typer.echo("Daemon offline; showing persisted state.", err=True)
        typer.echo(jobs_json(jobs))
    else:
        if offline:
            typer.echo("Daemon Offline — showing persisted state.", err=True)
        render_jobs(Console(), jobs)
