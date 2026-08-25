# Torrent CLI

Torrent CLI is a foreground, single-torrent BitTorrent downloader built with Python 3.12, Typer, Rich, and libtorrent 2.1.

## Requirements

- Python 3.12 (Windows, Linux, and macOS are supported by the application design)
- A compatible native libtorrent 2.1 Python binding
- A network connection for tracker/DHT downloads

The native binding is platform-specific. The project performs a smoke test before a real download; a missing or incompatible wheel must be fixed in the environment rather than replaced with a custom BitTorrent implementation.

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
# Windows: .venv\\Scripts\\activate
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
torrent download file.torrent --output ./downloads
torrent download "magnet:?xt=urn:btih:..." --output ./downloads
torrent inspect file.torrent
torrent inspect "magnet:?xt=urn:btih:..."
```

Limits are integer bytes per second; `0` means unlimited. The default metadata timeout is five minutes. Use `--debug` for sanitized tracker, peer, DHT, port-mapping, and state-transition diagnostics.

`download` also accepts `--download-limit`, `--upload-limit`, `--connections`,
`--listen-port`, `--metadata-timeout`, `--no-dht`, `--no-pex`, and `--no-lsd`.

## Architecture

Typer commands normalize arguments and invoke `TorrentEngine`. The engine owns the
libtorrent session, handle, statuses, peers, and alerts; it exposes typed metadata,
progress, and event models to the Rich UI. Validation and filesystem checks stay in
their own utility layers, so later daemon work can reuse the engine without moving
CLI code into the protocol layer.

## Exit codes

`0` success, `1` general error, `2` invalid CLI usage, `3` invalid torrent/magnet, `4` output or storage failure, `5` metadata/network failure, `6` torrent engine failure, and `130` user interruption.

## Notes and limitations

The application downloads only metadata explicitly supplied as a `.torrent` file or magnet URI. It does not search torrent sites, fetch remote `.torrent` URLs, execute downloaded files, or apply automatic post-processing.

Milestone 0 runs in the foreground and stops when the torrent completes. Closing or interrupting the application stops the active session; persistent background downloads, queues, resume databases, daemon startup, and configurable seeding belong to later milestones.

The first run may cause an operating-system firewall prompt because libtorrent listens for incoming TCP/uTP connections. The application does not modify firewall rules or VPN configuration. Logs are written to `~/.torrent-cli/logs/torrent.log` and never include raw magnet URIs by default.

If the native binding cannot be imported, run `python scripts/check_libtorrent.py`
before troubleshooting the application. The binding must match Python 3.12 and the
machine architecture; this project does not substitute a custom BitTorrent protocol.
Network warnings such as a failed tracker, DHT peer, or UPnP mapping are nonfatal while
other discovery paths remain available. Use the log file with `--debug` when diagnosing
firewall, port binding, metadata, or peer-discovery problems.
