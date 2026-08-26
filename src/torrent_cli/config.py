from __future__ import annotations

import logging
import os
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
