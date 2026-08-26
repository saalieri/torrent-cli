from __future__ import annotations

import typer
from rich.console import Console

from torrent_cli.services.job_query import JobQueryService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.ui.jobs import render_events, render_status
from torrent_cli.utils.job_output import status_json


def run_status(identifier: str, json_output: bool, include_events: bool) -> None:
    database = Database()
    database.initialize()
    try:
        query = JobQueryService(JobRepository(database), EventRepository(database))
        job = query.get_job(identifier)
        events = query.events_for(job.id) if include_events else None
        console = Console()
        if json_output:
            typer.echo(status_json(job, events))
        else:
            render_status(console, job)
            if events is not None:
                render_events(console, events)
    finally:
        database.dispose()
