from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from torrent_cli.exceptions.storage import StorageError
from torrent_cli.storage.database import Database

ResultT = TypeVar("ResultT")


def _is_locked(error: OperationalError) -> bool:
    return "locked" in str(error).lower() or "busy" in str(error).lower()


class RepositoryBase:
    def __init__(self, database: Database) -> None:
        self.database = database

    def _read(self, operation: Callable[[Session], ResultT]) -> ResultT:
        try:
            with self.database.session() as session:
                return operation(session)
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError(f"database read failed: {exc}") from exc

    def _write(self, operation: Callable[[Session], ResultT]) -> ResultT:
        for attempt in range(2):
            try:
                with self.database.session() as session:
                    result = operation(session)
                    session.commit()
                    return result
            except OperationalError as exc:
                if not _is_locked(exc) or attempt:
                    raise StorageError(f"database write failed: {exc}") from exc
                time.sleep(0.25)
            except StorageError:
                raise
            except Exception as exc:
                raise StorageError(f"database write failed: {exc}") from exc
        raise StorageError("database write failed after bounded retry")
