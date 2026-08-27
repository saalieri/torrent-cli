from __future__ import annotations

import typer
from rich.console import Console

from torrent_cli.config import get_database_path
from torrent_cli.ipc.client import IpcClient
from torrent_cli.ipc.errors import DaemonUnavailableError
from torrent_cli.services.job_query import JobQueryService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.ui.jobs import render_events, render_status
from torrent_cli.utils.job_output import event_from_dict, job_from_dict, status_json


def run_status(identifier: str, json_output: bool, include_events: bool) -> None:
    offline = False
    try:
        result = IpcClient().request(
            "job.get", {"identifier": identifier, "events": include_events}
        )
        job = job_from_dict(result["job"])
        events = (
            [event_from_dict(item) for item in result.get("events", [])] if include_events else None
        )
    except DaemonUnavailableError:
        offline = True
        path = get_database_path()
        if not path.exists():
            from torrent_cli.exceptions.storage import JobNotFoundError

            raise JobNotFoundError(f"no torrent job matches '{identifier}'") from None
        database = Database(path, read_only=True)
        try:
            database.health_check()
            query = JobQueryService(JobRepository(database), EventRepository(database))
            job = query.get_job(identifier)
            events = query.events_for(job.id) if include_events else None
        finally:
            database.dispose()
    console = Console()
    if offline and not json_output:
        typer.echo("Daemon Offline — showing persisted state.", err=True)
    elif offline:
        typer.echo("Daemon offline; showing persisted state.", err=True)
    if json_output:
        typer.echo(status_json(job, events))
    else:
        render_status(console, job)
        if events is not None:
            render_events(console, events)
