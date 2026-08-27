from __future__ import annotations

from typing import Any


def configure_sqlite_connection(dbapi_connection: Any, _: Any) -> None:
    """Apply the SQLite policy to every connection opened by the application."""

    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


def configure_sqlite_readonly_connection(dbapi_connection: Any, _: Any) -> None:
    """Apply read-safe connection settings without attempting WAL changes."""

    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()
