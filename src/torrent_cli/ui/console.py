from __future__ import annotations

from rich.console import Console
from rich.live import Live
from rich.table import Table

from torrent_cli.models.events import EngineEvent, EventSeverity
from torrent_cli.models.progress import DownloadProgress, TorrentState
from torrent_cli.models.torrent import TorrentMetadata
from torrent_cli.utils.formatting import (
    calculate_eta,
    format_bytes,
    format_duration,
    format_percentage,
    format_rate,
)


class ConsoleUi:
    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console()
        self._live: Live | None = None

    def startup(self, source_label: str, source_type: str, output: str) -> None:
        self.console.print("[bold]Torrent CLI[/bold]\n")
        self.console.print(f"Source       {source_label}", markup=False)
        self.console.print(f"Type         {source_type}", markup=False)
        self.console.print(f"Output       {output}\n", markup=False)
        self.console.print("Initializing BitTorrent session...")

    def metadata(self, metadata: TorrentMetadata) -> None:
        self.console.print("\n[bold]Metadata received[/bold]")
        self.console.print(f"Name         {metadata.name}", markup=False)
        self.console.print(f"Size         {format_bytes(metadata.total_size)}", markup=False)
        self.console.print(f"Files        {metadata.file_count}", markup=False)
        self.console.print(f"Pieces       {metadata.piece_count:,}", markup=False)

    def metadata_waiting(self, elapsed: float, progress: DownloadProgress) -> None:
        table = Table.grid(padding=(0, 2))
        table.add_row("Status", "Waiting for torrent metadata")
        table.add_row(
            "DHT",
            "Enabled" if progress.state is TorrentState.FETCHING_METADATA else "Starting",
        )
        table.add_row("Peers", str(progress.peers))
        table.add_row("Connections", str(progress.connections))
        table.add_row("Elapsed", format_duration(elapsed))
        self._update_live(table)

    def download(self, progress: DownloadProgress) -> None:
        eta = calculate_eta(progress.remaining_bytes, progress.download_rate)
        table = Table.grid(padding=(0, 2))
        table.add_row("Status", progress.state.value.title())
        table.add_row("Progress", format_percentage(progress.progress))
        table.add_row(
            "Downloaded",
            f"{format_bytes(progress.downloaded_bytes)} / {format_bytes(progress.total_bytes)}",
        )
        table.add_row("Down", format_rate(progress.download_rate))
        table.add_row("Up", format_rate(progress.upload_rate))
        table.add_row("Peers", str(progress.peers))
        table.add_row("Seeds", str(progress.seeds))
        table.add_row("Connections", str(progress.connections))
        table.add_row("ETA", format_duration(eta))
        self._update_live(table)

    def event(self, event: EngineEvent) -> None:
        if event.severity is EventSeverity.DEBUG:
            return
        if event.severity is EventSeverity.WARNING:
            style = "yellow"
        elif event.severity is EventSeverity.FATAL:
            style = "red"
        else:
            style = "cyan"
        self.console.print(event.message, style=style, markup=False)

    def completed(self, metadata: TorrentMetadata, progress: DownloadProgress, output: str) -> None:
        self.stop_live()
        self.console.print("\n[bold green]Download complete.[/bold green]")
        self.console.print(f"Name          {metadata.name}", markup=False)
        self.console.print(f"Size          {format_bytes(metadata.total_size)}", markup=False)
        self.console.print(f"Output        {output}", markup=False)
        self.console.print(f"Average Speed {format_rate(progress.download_rate)}", markup=False)

    def stop_live(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None

    def _update_live(self, renderable: Table) -> None:
        if self._live is None:
            self._live = Live(renderable, console=self.console, refresh_per_second=1)
            self._live.start()
        else:
            self._live.update(renderable)
