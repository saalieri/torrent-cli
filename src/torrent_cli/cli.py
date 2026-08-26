from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer

from torrent_cli import __version__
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

app = typer.Typer(
    name="torrent",
    help="Foreground BitTorrent downloader.",
    no_args_is_help=True,
    add_completion=False,
)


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
        run_download(source, output, settings, debug)

    _run(command)


@app.command()
def inspect(
    source: Annotated[str, typer.Argument(help="A .torrent path or magnet URI.")],
    debug: Annotated[bool, typer.Option("--debug")] = False,
) -> None:
    _run(lambda: run_inspect(source, debug))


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
