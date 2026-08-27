from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer

from torrent_cli import __version__
from torrent_cli.commands.add import run_add
from torrent_cli.commands.daemon import (
    run_restart,
    run_start,
    run_stop,
)
from torrent_cli.commands.daemon import (
    run_status as run_daemon_status,
)
from torrent_cli.commands.download import make_settings, run_download, run_inspect
from torrent_cli.commands.jobs import run_jobs
from torrent_cli.commands.status import run_status
from torrent_cli.engine.alerts import redact_sensitive
from torrent_cli.exceptions.storage import DatabaseUnavailableError, StorageError
from torrent_cli.exceptions.torrent import (
    ConfigurationError,
    InsufficientDiskSpaceError,
    InvalidMagnetError,
    InvalidTorrentError,
    MetadataUnavailableError,
    OutputDirectoryError,
    TorrentCliError,
)
from torrent_cli.ipc.errors import DaemonError, DaemonUnavailableError, IpcError

app = typer.Typer(
    name="torrent",
    help="Local daemon-backed BitTorrent downloader.",
    no_args_is_help=True,
    add_completion=False,
)
daemon_app = typer.Typer(name="daemon", help="Manage the background torrent daemon.")
app.add_typer(daemon_app)


def _version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[bool, typer.Option("--version", callback=_version, is_eager=True)] = False,
) -> None:
    del version


def _run(command: Callable[[], None]) -> None:
    try:
        command()
    except KeyboardInterrupt:
        typer.echo("Stopping torrent session.", err=True)
        raise typer.Exit(code=130) from None
    except (InvalidTorrentError, InvalidMagnetError) as exc:
        typer.echo(f"ERROR: {redact_sensitive(str(exc))}", err=True)
        raise typer.Exit(code=3) from None
    except (OutputDirectoryError, InsufficientDiskSpaceError) as exc:
        typer.echo(f"ERROR: {redact_sensitive(str(exc))}", err=True)
        raise typer.Exit(code=4) from None
    except MetadataUnavailableError as exc:
        typer.echo(f"ERROR: {redact_sensitive(str(exc))}", err=True)
        raise typer.Exit(code=5) from None
    except ConfigurationError as exc:
        typer.echo(f"ERROR: {redact_sensitive(str(exc))}", err=True)
        raise typer.Exit(code=2) from None
    except DatabaseUnavailableError as exc:
        typer.echo(f"ERROR: {redact_sensitive(str(exc))}", err=True)
        raise typer.Exit(code=4) from None
    except StorageError as exc:
        typer.echo(f"ERROR: {redact_sensitive(str(exc))}", err=True)
        raise typer.Exit(code=1) from None
    except DaemonError as exc:
        code = {
            "DAEMON_BUSY": 11,
            "DAEMON_STOPPING": 11,
            "DAEMON_UNAVAILABLE": 10,
            "DAEMON_STARTUP_FAILED": 13,
            "DAEMON_SHUTDOWN_FAILED": 14,
            "JOB_NOT_FOUND": 1,
            "AMBIGUOUS_JOB": 1,
            "INSPECTION_NOT_FOUND": 1,
            "DATABASE_ERROR": 1,
        }.get(exc.code, 12)
        typer.echo(f"ERROR: {redact_sensitive(exc.message)}", err=True)
        raise typer.Exit(code=code) from None
    except IpcError as exc:
        typer.echo(f"ERROR: {redact_sensitive(str(exc))}", err=True)
        raise typer.Exit(code=10 if isinstance(exc, DaemonUnavailableError) else 12) from None
    except TorrentCliError as exc:
        typer.echo(f"ERROR: {redact_sensitive(str(exc))}", err=True)
        raise typer.Exit(code=6) from None
    except Exception as exc:
        typer.echo(f"ERROR: {redact_sensitive(str(exc))}", err=True)
        raise typer.Exit(code=1) from None


@app.command()
def download(
    source: Annotated[str, typer.Argument(help="A .torrent path or magnet URI.")],
    output: Annotated[Path, typer.Option("--output", "-o", help="Directory for downloaded files.")],
    download_limit: Annotated[
        int, typer.Option(min=0, help="Download limit in bytes/second; 0 is unlimited.")
    ] = 0,
    upload_limit: Annotated[
        int, typer.Option(min=0, help="Upload limit in bytes/second; 0 is unlimited.")
    ] = 0,
    connections: Annotated[int, typer.Option(min=1, help="Maximum peer connections.")] = 250,
    listen_port: Annotated[int, typer.Option(min=1, max=65535, help="First listen port.")] = 6881,
    metadata_timeout: Annotated[
        float, typer.Option(min=0.001, help="Magnet metadata timeout in seconds.")
    ] = 300.0,
    no_dht: Annotated[bool, typer.Option("--no-dht")] = False,
    no_pex: Annotated[bool, typer.Option("--no-pex")] = False,
    no_lsd: Annotated[bool, typer.Option("--no-lsd")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print machine-readable JSON.")
    ] = False,
) -> None:
    def command() -> None:
        settings = make_settings(
            download_limit,
            upload_limit,
            connections,
            listen_port,
            metadata_timeout,
            no_dht,
            no_pex,
            no_lsd,
        )
        run_download(source, output, settings, debug, json_output=json_output)

    _run(command)


@app.command()
def inspect(
    source: Annotated[str, typer.Argument(help="A .torrent path or magnet URI.")],
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    _run(lambda: run_inspect(source, debug))


@app.command("add")
def add(
    source: Annotated[str, typer.Argument(help="A .torrent path or magnet URI.")],
    output: Annotated[Path, typer.Option("--output", "-o", help="Directory for downloaded files.")],
    download_limit: Annotated[int, typer.Option(min=0)] = 0,
    upload_limit: Annotated[int, typer.Option(min=0)] = 0,
    connections: Annotated[int, typer.Option(min=1)] = 250,
    listen_port: Annotated[int, typer.Option(min=1, max=65535)] = 6881,
    metadata_timeout: Annotated[float, typer.Option(min=0.001)] = 300.0,
    no_dht: Annotated[bool, typer.Option("--no-dht")] = False,
    no_pex: Annotated[bool, typer.Option("--no-pex")] = False,
    no_lsd: Annotated[bool, typer.Option("--no-lsd")] = False,
    debug: Annotated[bool, typer.Option("--debug")] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print machine-readable JSON.")
    ] = False,
) -> None:
    def command() -> None:
        settings = make_settings(
            download_limit,
            upload_limit,
            connections,
            listen_port,
            metadata_timeout,
            no_dht,
            no_pex,
            no_lsd,
        )
        run_add(source, output, settings, debug, json_output)

    _run(command)


@app.command("jobs")
def jobs(
    status: Annotated[str | None, typer.Option(help="Filter by job status.")] = None,
    limit: Annotated[int, typer.Option(min=1, max=1000, help="Maximum jobs to display.")] = 50,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print machine-readable JSON.")
    ] = False,
) -> None:
    _run(lambda: run_jobs(status, limit, json_output))


@app.command("status")
def status(
    job_id: Annotated[str, typer.Argument(help="Full job UUID or an unambiguous prefix.")],
    json_output: Annotated[
        bool, typer.Option("--json", help="Print machine-readable JSON.")
    ] = False,
    events: Annotated[bool, typer.Option("--events", help="Include lifecycle events.")] = False,
) -> None:
    _run(lambda: run_status(job_id, json_output, events))


@daemon_app.command("start")
def daemon_start() -> None:
    _run(run_start)


@daemon_app.command("stop")
def daemon_stop() -> None:
    _run(run_stop)


@daemon_app.command("restart")
def daemon_restart() -> None:
    _run(run_restart)


@daemon_app.command("status")
def daemon_status() -> None:
    _run(run_daemon_status)
