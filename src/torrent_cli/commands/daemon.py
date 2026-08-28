from __future__ import annotations

import typer
from rich.console import Console

from torrent_cli.config import get_database_path
from torrent_cli.daemon.launcher import DaemonLauncher
from torrent_cli.ipc.errors import DaemonError
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.utils.formatting import format_bytes


def run_start() -> None:
    result = DaemonLauncher().start()
    typer.echo(f"Torrent daemon running (PID {result.get('pid', 'unknown')}).")


def run_stop() -> None:
    launcher = DaemonLauncher()
    stopped, active_job_ids = launcher.stop_result()
    typer.echo("Torrent daemon stopped." if stopped else "Torrent daemon already stopped.")
    if not stopped:
        return
    database_path = get_database_path()
    if not database_path.exists():
        return
    try:
        database = Database(database_path, read_only=True)
        try:
            jobs = JobRepository(database)
            interrupted = [jobs.get(job_id) for job_id in active_job_ids]
        finally:
            database.dispose()
    except Exception:
        return
    for job in interrupted:
        if job is not None and job.status.value == "interrupted":
            typer.echo(
                f"Interrupted job {job.id}; downloaded {format_bytes(job.wanted_done_bytes)}."
            )


def run_restart() -> None:
    result = DaemonLauncher().restart()
    typer.echo(f"Torrent daemon restarted (instance {result.get('instance_id', 'unknown')}).")


def run_status() -> None:
    result = DaemonLauncher().status()
    state = str(result.get("state", "stopped")).upper()
    console = Console()
    console.print("[bold]Torrent Daemon[/bold]\n")
    console.print(f"Status       {state.title()}")
    for key, label in (
        ("pid", "PID"),
        ("instance_id", "Instance"),
        ("uptime_seconds", "Uptime"),
        ("protocol_version", "Protocol"),
        ("app_version", "Version"),
        ("active_count", "Active"),
        ("max_active_downloads", "Maximum Active"),
        ("download_rate_bps", "Download Rate"),
        ("upload_rate_bps", "Upload Rate"),
        ("peer_count", "Peers"),
        ("seed_count", "Seeds"),
        ("database", "Database"),
        ("engine", "Engine"),
        ("ipc", "IPC"),
        ("main_loop", "Main Loop"),
    ):
        if key in result and result[key] is not None:
            console.print(f"{label:<18}{result[key]}")
    if str(result.get("state")) != "running":
        raise DaemonError("DAEMON_UNAVAILABLE", "torrent daemon is not running")
