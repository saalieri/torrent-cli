# Torrent CLI

Torrent CLI is a local-daemon, concurrent BitTorrent downloader built with
Python 3.12, Typer, Rich, libtorrent 2.1.1, and a durable SQLite job store.

## Requirements

- Python 3.12 (Windows, Linux, and macOS are supported by the application design)
- A compatible native libtorrent 2.1 Python binding
- A network connection for tracker/DHT downloads
- Writable application data and download directories

The native binding is platform-specific. Run the smoke test before a real
download; a missing or incompatible wheel must be fixed in the environment rather
than replaced with a custom BitTorrent implementation.

## Installation

Using uv:

```bash
uv python install 3.12
uv venv --python 3.12
uv sync
```

Using standard venv and pip:

```bash
python3.12 -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
python -m pip install -e .
```

Run the binding smoke test with:

```bash
python scripts/check_libtorrent.py
```

## Usage

```bash
torrent --help
torrent --version
torrent daemon start
torrent daemon status
torrent add file.torrent --output ./downloads
torrent download file.torrent --output ./downloads
torrent download "magnet:?xt=urn:btih:..." --output ./downloads
torrent inspect file.torrent
torrent inspect "magnet:?xt=urn:btih:..."
torrent jobs
torrent jobs --status completed --limit 20
torrent jobs --json
torrent status JOB_ID
torrent status JOB_ID --events --json
torrent watch
torrent history
torrent history --status completed --json
torrent daemon stop
torrent daemon restart
```

### Protocol mismatch recovery

If any command reports `unsupported daemon protocol version`, it is reading the
same per-user daemon endpoint as every other terminal. This usually means an
older daemon left `runtime/daemon.json` behind after a crash. Update the CLI
(`uv sync`), then verify that the PID recorded in that file is no longer
running. Remove only that stale `daemon.json` and start the current daemon
again; do not remove `runtime/daemon.lock`. A live older daemon must be stopped
with its matching CLI before starting this version. When
`TORRENT_CLI_DATA_DIR` is set, use its `runtime/daemon.json` instead of the
platform default path. Current versions also recover dead incompatible
endpoints automatically during daemon start and IPC-based commands.

On Windows, the manual recovery check is:

```powershell
$endpoint = Join-Path $env:LOCALAPPDATA 'torrent-cli\runtime\daemon.json'
$meta = Get-Content -LiteralPath $endpoint -Raw | ConvertFrom-Json
if (Get-Process -Id ([int]$meta.pid) -ErrorAction SilentlyContinue) {
    throw "An older torrent daemon is still running; stop it with its matching CLI."
}
Remove-Item -LiteralPath $endpoint -Force
uv run torrent daemon start
```

On Linux, use:

```bash
endpoint="${TORRENT_CLI_DATA_DIR:-$HOME/.local/share/torrent-cli}/runtime/daemon.json"
pid=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pid"])' "$endpoint")
if kill -0 "$pid" 2>/dev/null; then
  echo "An older torrent daemon is still running; stop it with its matching CLI." >&2
  exit 1
fi
rm -f -- "$endpoint"
uv run torrent daemon start
```

On macOS, use:

```bash
endpoint="${TORRENT_CLI_DATA_DIR:-$HOME/Library/Application Support/torrent-cli}/runtime/daemon.json"
pid=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pid"])' "$endpoint")
if kill -0 "$pid" 2>/dev/null; then
  echo "An older torrent daemon is still running; stop it with its matching CLI." >&2
  exit 1
fi
rm -f -- "$endpoint"
uv run torrent daemon start
```

Leave `runtime/daemon.lock` in place on every operating system.

`add` and its compatibility alias `download` accept `--download-limit`, `--upload-limit`, `--connections`,
`--listen-port`, `--metadata-timeout`, `--no-dht`, `--no-pex`, `--no-lsd`, and
`--debug`. Limits are non-negative bytes/second (`0` means unlimited); ports are
`1..65535`, and connections/timeouts must be positive. `jobs` lists newest jobs
first (up to 1000); `status` accepts a full UUID or an unambiguous prefix.

The daemon accepts up to three active torrents by default. Override this at
daemon startup with `TORRENT_CLI_MAX_ACTIVE_DOWNLOADS` (between 1 and 32).
Submissions beyond the active limit are rejected rather than queued. `watch`
shows all active jobs and aggregate rates; `history` lists completed, failed,
and interrupted jobs. Ctrl+C only closes a watcher; it does not stop the daemon
or interrupt downloads.

The local IPC protocol is version 2 and is authenticated with the per-user key
under `runtime/ipc.key`; only loopback connections are accepted. Dashboard
snapshots are read-only cached daemon state, so `watch` remains responsive while
SQLite or libtorrent work is in progress.

## Persistent jobs and data locations

The detached daemon initializes an Alembic-managed SQLite database. `jobs` and
`status` use authenticated IPC while it is online and read the existing database
without writes when it is offline. `inspect` creates no job and `--version` is
database-free. By default the application uses the
platform data directory:

- Windows: `%LOCALAPPDATA%\torrent-cli\data\torrent.db`
- Linux: `~/.local/share/torrent-cli/data/torrent.db`
- macOS: `~/Library/Application Support/torrent-cli/data/torrent.db`

Set `TORRENT_CLI_DATA_DIR` to replace the application root for development and
tests. Logs are written under that root at `logs/torrent.log` and
`logs/daemon.log`; runtime metadata, the IPC key, and singleton lock live under
`runtime/`. Every submission creates a job before daemon-side validation, records
significant lifecycle events, and persists progress snapshots about every three
seconds.
Raw magnet URIs and tracker credentials are kept out of console output, JSON,
events, and logs; the private local database stores the submitted magnet for job
bookkeeping.

## Architecture

Typer commands parse arguments and communicate over authenticated localhost IPC.
The daemon owns one long-lived libtorrent session, all active handles, lifecycle
transitions, runtime snapshots, and job writes. The IPC thread only validates
and queues requests; the daemon control thread owns the engine and repositories.

## Exit codes

`0` success, `1` general error, `2` invalid CLI usage, `3` invalid torrent/magnet,
`4` output or storage failure, `5` metadata/network failure, `6` torrent engine
failure, `10` daemon unavailable, `11` daemon busy, `12` IPC/protocol failure,
`13` daemon startup failure, `14` daemon shutdown failure, and `130` user
interruption.

## Notes, firewall, and limitations

The application downloads only metadata explicitly supplied as a `.torrent` file
or magnet URI. It does not search torrent sites, fetch remote `.torrent` URLs,
execute downloaded files, or apply automatic post-processing.

The detached daemon supports multiple active torrents up to the configured
limit. Additional submissions are rejected with no queued job; automatic
queueing is introduced in Milestone 4. `torrent add`
automatically starts the daemon when necessary, while `torrent download` is a
compatibility alias. A hard daemon crash can leave a transient state temporarily;
the next daemon startup reconciles it to `INTERRUPTED` without automatic resume.
The daemon is not a Windows Service, systemd service, or launchd service, and
behavior after user logoff/reboot is not guaranteed like a native service.

The first run may cause an operating-system firewall prompt because libtorrent
listens for incoming TCP/uTP connections. The application does not modify firewall
rules or VPN configuration. Tracker, DHT, peer, and UPnP/NAT-PMP mapping warnings
are nonfatal while another discovery path remains available. Use `--debug` and the
sanitized daemon/torrent logs when diagnosing firewall, port binding, metadata, or
peer discovery. IPC authentication is local HMAC, not encryption, and endpoints
are always restricted to `127.0.0.1`.

If the native binding cannot be imported, run `python scripts/check_libtorrent.py`
before troubleshooting. The binding must match Python 3.12 and the machine
architecture; this project does not substitute a custom BitTorrent protocol.
