# Torrent CLI

Torrent CLI is a local-daemon, single-torrent BitTorrent downloader built with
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
torrent daemon stop
torrent daemon restart
```

`add` and its compatibility alias `download` accept `--download-limit`, `--upload-limit`, `--connections`,
`--listen-port`, `--metadata-timeout`, `--no-dht`, `--no-pex`, `--no-lsd`, and
`--debug`. Limits are non-negative bytes/second (`0` means unlimited); ports are
`1..65535`, and connections/timeouts must be positive. `jobs` lists newest jobs
first (up to 1000); `status` accepts a full UUID or an unambiguous prefix.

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
The daemon owns one long-lived libtorrent session, the active handle, lifecycle
transitions, and active-job writes. The IPC thread only validates and queues
requests; the daemon control thread owns the engine and repositories.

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

Milestone 2 runs as a detached user process and supports one active torrent at a
time. Additional submissions are rejected while the daemon is busy; concurrent
downloading arrives in Milestone 3 and queueing in Milestone 4. `torrent add`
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
