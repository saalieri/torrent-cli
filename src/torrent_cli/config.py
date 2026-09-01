from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

from platformdirs import user_data_dir


def get_app_data_directory() -> Path:
    """Return the private application root, honoring the test/dev override."""

    override = os.environ.get("TORRENT_CLI_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return Path(user_data_dir("torrent-cli", appauthor=False)).resolve()


def get_database_path() -> Path:
    return get_app_data_directory() / "data" / "torrent.db"


def get_log_path() -> Path:
    return get_app_data_directory() / "logs" / "torrent.log"


def get_runtime_directory() -> Path:
    return get_app_data_directory() / "runtime"


def get_endpoint_path() -> Path:
    return get_runtime_directory() / "daemon.json"


def get_lock_path() -> Path:
    return get_runtime_directory() / "daemon.lock"


def get_ipc_key_path() -> Path:
    return get_runtime_directory() / "ipc.key"


def get_daemon_log_path() -> Path:
    return get_app_data_directory() / "logs" / "daemon.log"


def configure_logging(debug: bool = False, log_path: Path | None = None) -> logging.Logger:
    destination = log_path or get_log_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("torrent_cli")
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    handler = logging.FileHandler(destination, encoding="utf-8")
    handler.setLevel(logging.DEBUG if debug else logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(handler)
    return logger


def configure_daemon_logging(debug: bool = False) -> logging.Logger:
    destination = get_daemon_log_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("torrent_cli.daemon")
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    # The detached process must never leak diagnostics (including noisy
    # dropped-alert messages) through the root/lastResort handler to a user's
    # console.  Rich is the only foreground status renderer.
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    handler = RotatingFileHandler(
        destination, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    handler.setLevel(logging.DEBUG if debug else logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(handler)
    return logger
