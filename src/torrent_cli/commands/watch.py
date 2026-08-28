from __future__ import annotations

import time
from typing import Any

from rich.console import Console, Group
from rich.live import Live
from rich.table import Table
from rich.text import Text

from torrent_cli.ipc.client import IpcClient
from torrent_cli.ipc.errors import (
    DaemonError,
    DaemonUnavailableError,
    IpcRequestTimeoutError,
    IpcResponseLostError,
)
from torrent_cli.utils.formatting import (
    format_bytes,
    format_duration,
    format_percentage,
    format_rate,
)


def run_watch(interval: float = 1.0, completed: int = 5) -> None:
    client = IpcClient()
    try:
        first = client.request("dashboard.snapshot", {"completed": completed})
    except KeyboardInterrupt:
        # A watcher never owns downloads.  Interrupting before the first
        # successful connection should therefore be a clean, successful exit
        # just like interrupting an already-rendering dashboard.
        return
    except DaemonUnavailableError as exc:
        raise DaemonError("DAEMON_UNAVAILABLE", "daemon is not running") from exc
    console = Console()
    last_instance = str(first.get("daemon_instance_id", ""))
    connected = True
    next_refresh = time.monotonic()
    try:
        with Live(_render(first), console=console, refresh_per_second=4) as live:
            while True:
                delay = max(0.0, next_refresh - time.monotonic())
                if delay:
                    time.sleep(delay)
                try:
                    # Once disconnected, use a one-second bounded probe so a
                    # watch with a long display interval still reports
                    # reconnecting promptly.  Normal refreshes retain the
                    # configured interval and request deadline.
                    snapshot = client.request(
                        "dashboard.snapshot",
                        {"completed": completed},
                        timeout=1.0 if not connected else None,
                    )
                    instance = str(snapshot.get("daemon_instance_id", ""))
                    if instance != last_instance:
                        snapshot = dict(snapshot)
                        snapshot["_notice"] = "Daemon restarted."
                        last_instance = instance
                    connected = True
                    live.update(_render(snapshot))
                except (DaemonUnavailableError, IpcRequestTimeoutError, IpcResponseLostError):
                    connected = False
                    live.update(_disconnected())
                except DaemonError as exc:
                    if exc.code != "DAEMON_UNAVAILABLE":
                        raise
                    connected = False
                    live.update(_disconnected())
                next_refresh = time.monotonic() + (interval if connected else 1.0)
    except KeyboardInterrupt:
        return


def _render(snapshot: dict[str, Any]) -> Group:
    aggregate = snapshot.get("aggregate", {})
    header = Table.grid(padding=(0, 2))
    header.add_row("Daemon", str(snapshot.get("state", "unknown")).upper())
    header.add_row(
        "Active", f"{snapshot.get('active_count', 0)} / {snapshot.get('max_active_downloads', 0)}"
    )
    header.add_row("Uptime", format_duration(float(snapshot.get("uptime_seconds", 0))))
    header.add_row(
        "Health",
        " / ".join(
            str(snapshot.get(key, "unknown")) for key in ("database", "engine", "ipc", "main_loop")
        ),
    )
    header.add_row("Down", format_rate(int(aggregate.get("download_rate_bps", 0))))
    header.add_row("Up", format_rate(int(aggregate.get("upload_rate_bps", 0))))
    header.add_row("Peers", str(aggregate.get("peer_count", 0)))
    header.add_row("Seeds", str(aggregate.get("seed_count", 0)))
    table = Table(show_header=True, header_style="bold")
    table.add_column("ID")
    table.add_column("Name")
    table.add_column("Status")
    table.add_column("Progress", justify="right")
    table.add_column("Down", justify="right")
    table.add_column("Peers", justify="right")
    table.add_column("Seeds", justify="right")
    table.add_column("ETA", justify="right")
    for item in snapshot.get("active", []):
        percentage = item.get("progress")
        state = str(item.get("status", "")).upper()
        if state == "CREATED":
            state = "VALIDATING"
        progress = (
            format_percentage(float(percentage))
            if percentage is not None
            else ("METADATA" if state in {"FETCHING_METADATA", "METADATA"} else "PENDING")
        )
        eta = format_duration(item["eta_seconds"]) if item.get("eta_seconds") is not None else "-"
        table.add_row(
            str(item.get("id", ""))[:8],
            _truncate(str(item.get("name") or "-"), 28),
            state,
            progress,
            format_rate(int(item.get("download_rate_bps", 0))),
            str(item.get("peer_count", 0)),
            str(item.get("seed_count", 0)),
            eta,
        )
    if not snapshot.get("active"):
        table.add_row("-", "No active downloads", "-", "-", "-", "-", "-", "-")
    completed = Table(show_header=True, header_style="bold")
    completed.add_column("ID")
    completed.add_column("Name")
    completed.add_column("Size", justify="right")
    for item in snapshot.get("recent_completed", []):
        completed.add_row(
            str(item.get("id", ""))[:8],
            _truncate(str(item.get("name") or "-"), 28),
            format_bytes(int(item.get("wanted_total_bytes") or 0)),
        )
    notice = snapshot.get("_notice")
    return Group(
        Text("Torrent CLI"),
        header,
        Text("ACTIVE DOWNLOADS", style="bold"),
        table,
        Text("RECENTLY COMPLETED", style="bold"),
        completed,
        Text(str(notice), style="yellow") if notice else Text(""),
    )


def _disconnected() -> Group:
    return Group(Text("Torrent CLI"), Text("Daemon connection lost. Retrying...", style="yellow"))


def _truncate(value: str, maximum: int) -> str:
    return value if len(value) <= maximum else value[: maximum - 3] + "..."
