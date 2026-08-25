from __future__ import annotations

import logging
from pathlib import Path


def configure_logging(debug: bool = False, log_path: Path | None = None) -> logging.Logger:
    destination = log_path or (Path.home() / ".torrent-cli" / "logs" / "torrent.log")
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
