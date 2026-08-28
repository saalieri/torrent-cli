from __future__ import annotations

from datetime import datetime

from rich.console import Console
from rich.table import Table
from rich.text import Text

from torrent_cli.models.job import DownloadJob, JobEvent, JobStatus
from torrent_cli.utils.formatting import format_bytes, format_percentage, format_rate


def render_jobs(console: Console, jobs: list[DownloadJob], title: str = "Torrent Jobs") -> None:
    console.print(f"[bold]{title}[/bold]")
    table = Table(show_header=True, header_style="bold")
    table.add_column("ID")
    table.add_column("Name")
    table.add_column("Status")
    table.add_column("Progress", justify="right")
    table.add_column("Down", justify="right")
    prefixes = [job.id[:8] for job in jobs]
    for job in jobs:
        progress = format_percentage(job.progress) if job.progress is not None else "Pending"
        if job.progress is None and job.status is JobStatus.FETCHING_METADATA:
            progress = "Fetching metadata"
        rate = format_rate(job.download_rate_bps) if job.download_rate_bps else "-"
        prefix = job.id[:8]
        identifier = prefix if prefixes.count(prefix) == 1 else job.id
        table.add_row(
            Text(identifier),
            Text(job.name or "-"),
            Text(job.status.value.upper()),
            Text(progress),
            Text(rate),
        )
    console.print(table)


def render_status(console: Console, job: DownloadJob) -> None:
    console.print("[bold]Job[/bold]")
    rows = [
        ("ID", job.id),
        ("Name", job.name or "-"),
        ("Status", job.status.value.upper()),
        ("Source Type", job.source_type.storage_value),
        ("Output", str(job.output_path)),
        (
            "Progress",
            (
                format_percentage(job.progress)
                if job.progress is not None
                else (
                    "Fetching metadata" if job.status is JobStatus.FETCHING_METADATA else "Pending"
                )
            ),
        ),
        (
            "Downloaded",
            (
                f"{format_bytes(job.wanted_done_bytes)} / {format_bytes(job.wanted_total_bytes)}"
                if job.wanted_total_bytes is not None
                else f"{format_bytes(job.wanted_done_bytes)} / -"
            ),
        ),
        ("Down", format_rate(job.download_rate_bps)),
        ("Up", format_rate(job.upload_rate_bps)),
        ("Peers", str(job.peer_count)),
        ("Seeds", str(job.seed_count)),
        ("Created", job.created_at.astimezone().strftime("%b %d, %Y %I:%M %p")),
        ("Started", _local_timestamp(job.started_at)),
        ("Last Update", job.updated_at.astimezone().strftime("%b %d, %Y %I:%M %p")),
    ]
    if job.error_code:
        rows.extend((("Error Code", job.error_code), ("Error", job.error_message or "-")))
    for label, value in rows:
        console.print(f"{label:<14}{value}", markup=False)


def render_events(console: Console, events: list[JobEvent]) -> None:
    console.print("\n[bold]Events[/bold]")
    table = Table(show_header=True, header_style="bold")
    table.add_column("Time")
    table.add_column("Type")
    table.add_column("Message")
    for event in events:
        table.add_row(
            Text(event.created_at.astimezone().strftime("%H:%M:%S")),
            Text(event.event_type.value),
            Text(event.message or ""),
        )
    console.print(table)


def _local_timestamp(value: datetime | None) -> str:
    return value.astimezone().strftime("%b %d, %Y %I:%M %p") if value else "-"
