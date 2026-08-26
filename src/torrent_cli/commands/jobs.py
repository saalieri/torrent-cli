from __future__ import annotations

import typer
from rich.console import Console

from torrent_cli.exceptions.torrent import ConfigurationError
from torrent_cli.models.job import JobStatus
from torrent_cli.services.job_query import JobQueryService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.ui.jobs import render_jobs
from torrent_cli.utils.job_output import jobs_json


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
    database = Database()
    database.initialize()
    try:
        query = JobQueryService(JobRepository(database), EventRepository(database))
        jobs = query.list_jobs(parsed_status, limit)
        if json_output:
            typer.echo(jobs_json(jobs))
        else:
            render_jobs(Console(), jobs)
    finally:
        database.dispose()
