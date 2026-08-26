from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect


def _config(path: Path) -> Config:
    config = Config()
    config.set_main_option(
        "script_location",
        str(Path(__file__).parents[2] / "src" / "torrent_cli" / "storage" / "migrations"),
    )
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path.as_posix()}")
    return config


def test_migration_upgrade_and_downgrade(tmp_path: Path) -> None:
    path = tmp_path / "migration.db"
    config = _config(path)
    command.upgrade(config, "head")
    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{path.as_posix()}")
    try:
        tables = set(inspect(engine).get_table_names())
        assert {"alembic_version", "download_jobs", "job_events"} <= tables
        indexes = {index["name"] for index in inspect(engine).get_indexes("download_jobs")}
        assert "download_jobs_status_idx" in indexes
        assert "download_jobs_source_fingerprint_idx" in indexes
    finally:
        engine.dispose()
    command.downgrade(config, "base")
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    try:
        assert "download_jobs" not in inspect(engine).get_table_names()
        assert "job_events" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()
