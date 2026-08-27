from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from torrent_cli.config import get_database_path
from torrent_cli.exceptions.storage import DatabaseUnavailableError
from torrent_cli.storage.sqlite import (
    configure_sqlite_connection,
    configure_sqlite_readonly_connection,
)


class Database:
    """Owns the SQLAlchemy engine and the centralized schema bootstrap."""

    def __init__(self, database_path: Path | None = None, *, read_only: bool = False) -> None:
        self.path = (database_path or get_database_path()).expanduser().resolve()
        self.read_only = read_only
        url = (
            f"sqlite:///file:{self.path.as_posix()}?mode=ro&uri=true"
            if read_only
            else f"sqlite:///{self.path.as_posix()}"
        )
        self.engine: Engine = create_engine(
            url,
            connect_args={"timeout": 5.0},
            future=True,
        )
        event.listen(
            self.engine,
            "connect",
            configure_sqlite_readonly_connection if read_only else configure_sqlite_connection,
        )
        self.session_factory = sessionmaker(
            bind=self.engine, expire_on_commit=False, autoflush=True
        )

    def initialize(self) -> None:
        if self.read_only:
            self.health_check()
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            config = Config()
            config.set_main_option(
                "script_location", str(Path(__file__).resolve().parent / "migrations")
            )
            config.set_main_option("sqlalchemy.url", f"sqlite:///{self.path.as_posix()}")
            with self.engine.begin() as connection:
                config.attributes["connection"] = connection
                try:
                    command.upgrade(config, "head")
                finally:
                    config.attributes.pop("connection", None)
            self.health_check()
        except Exception as exc:
            self.dispose()
            raise DatabaseUnavailableError(
                f"unable to initialize application database at {self.path}: {exc}"
            ) from exc

    def health_check(self) -> None:
        try:
            with self.session_factory() as session:
                session.execute(text("SELECT 1"))
                rows = session.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type = 'table' AND name IN "
                        "('alembic_version', 'download_jobs', 'job_events')"
                    )
                )
                tables = {row[0] for row in rows}
                required = {"alembic_version", "download_jobs", "job_events"}
                if tables != required:
                    missing = ", ".join(sorted(required - tables))
                    raise DatabaseUnavailableError(
                        f"database schema is incomplete (missing {missing})"
                    )
                revisions = {
                    row[0]
                    for row in session.execute(text("SELECT version_num FROM alembic_version"))
                }
                migration_config = Config()
                migration_config.set_main_option(
                    "script_location", str(Path(__file__).resolve().parent / "migrations")
                )
                heads = ScriptDirectory.from_config(migration_config).get_heads()
                if revisions != set(heads):
                    raise DatabaseUnavailableError(
                        "unsupported database revision: "
                        f"{sorted(revisions) or ['<empty>']}; expected {heads}"
                    )
                if session.execute(text("PRAGMA foreign_keys")).scalar() != 1:
                    raise DatabaseUnavailableError("SQLite foreign keys are disabled")
                if str(session.execute(text("PRAGMA journal_mode")).scalar()).lower() != "wal":
                    raise DatabaseUnavailableError("SQLite WAL mode is unavailable")
                if session.execute(text("PRAGMA busy_timeout")).scalar() != 5000:
                    raise DatabaseUnavailableError("SQLite busy timeout is not configured")
                if session.execute(text("PRAGMA synchronous")).scalar() != 1:
                    raise DatabaseUnavailableError("SQLite synchronous mode is not NORMAL")
        except Exception as exc:
            if isinstance(exc, DatabaseUnavailableError):
                raise
            raise DatabaseUnavailableError(f"database health check failed: {exc}") from exc

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self.session_factory()
        try:
            yield session
        finally:
            session.close()

    def dispose(self) -> None:
        self.engine.dispose()

    close = dispose
