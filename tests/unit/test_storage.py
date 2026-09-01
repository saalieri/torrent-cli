from __future__ import annotations

import hashlib
import os
import threading
from dataclasses import replace
from datetime import UTC
from pathlib import Path

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from torrent_cli.exceptions.storage import (
    AmbiguousJobIdError,
    DatabaseUnavailableError,
    InvalidStateTransitionError,
    JobNotFoundError,
    StorageError,
)
from torrent_cli.models.job import JobErrorCode, JobEventType, JobStatus
from torrent_cli.models.progress import DownloadProgress, TorrentState
from torrent_cli.services.job_lifecycle import JobLifecycleService
from torrent_cli.services.job_service import JobService
from torrent_cli.storage.database import Database
from torrent_cli.storage.repositories.events import EventRepository
from torrent_cli.storage.repositories.jobs import JobRepository
from torrent_cli.utils.job_sources import prepare_job_submission


def make_job(database: Database, source: str = "magnet:?xt=urn:btih:abc"):
    return JobService(JobRepository(database)).create(
        prepare_job_submission(source, Path("downloads"))
    )


@pytest.fixture
def database(tmp_path: Path):
    database = Database(tmp_path / "data" / "torrent.db")
    database.initialize()
    try:
        yield database
    finally:
        database.dispose()


def test_bootstrap_configures_schema_and_sqlite(database: Database) -> None:
    with database.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert str(connection.exec_driver_sql("PRAGMA journal_mode").scalar()).lower() == "wal"
        assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar() == 5000
        assert connection.exec_driver_sql("PRAGMA synchronous").scalar() == 1
        tables = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert {"alembic_version", "download_jobs", "job_events"} <= tables


def test_job_crud_prefix_filter_and_event_history(database: Database) -> None:
    jobs = JobRepository(database)
    events = EventRepository(database)
    first = make_job(database)
    second = make_job(database, "sample.torrent")

    assert jobs.get(first.id) == first
    assert jobs.get_by_identifier(first.id[:12]).id == first.id
    assert [job.id for job in jobs.list(limit=1)] == [second.id]
    assert jobs.list(JobStatus.CREATED, 10)[0].status is JobStatus.CREATED
    assert events.list_for_job(first.id)[0].event_type is JobEventType.JOB_CREATED

    with pytest.raises(JobNotFoundError):
        jobs.get_by_identifier("does-not-exist")

    # A prefix can be ambiguous even though full UUIDs remain unique.
    for job, identifier in ((first, "abc-1"), (second, "abc-2")):
        replacement = replace(job, id=identifier, source_fingerprint=identifier.ljust(64, "0"))
        jobs.create(
            replacement,
            replace(events.list_for_job(job.id)[0], id=0, job_id=identifier),
        )
    with pytest.raises(AmbiguousJobIdError):
        jobs.get_by_identifier("abc")


def test_lifecycle_transitions_and_terminal_rejection(database: Database) -> None:
    jobs = JobRepository(database)
    lifecycle = JobLifecycleService(jobs, EventRepository(database))
    job = make_job(database)
    job = lifecycle.transition(job, JobStatus.VALIDATING, JobEventType.VALIDATION_STARTED)
    job = lifecycle.transition(
        job, JobStatus.DOWNLOADING, JobEventType.DOWNLOAD_STARTED, "Download started"
    )
    job = lifecycle.complete(job, None)  # type: ignore[arg-type]
    assert job.status is JobStatus.COMPLETED
    assert len(EventRepository(database).list_for_job(job.id)) == 4
    with pytest.raises(InvalidStateTransitionError):
        lifecycle.transition(job, JobStatus.DOWNLOADING, JobEventType.DOWNLOAD_STARTED)


@pytest.mark.parametrize(
    ("initial", "target"),
    [
        (JobStatus.CREATED, JobStatus.VALIDATING),
        (JobStatus.CREATED, JobStatus.FAILED),
        (JobStatus.VALIDATING, JobStatus.FETCHING_METADATA),
        (JobStatus.VALIDATING, JobStatus.DOWNLOADING),
        (JobStatus.VALIDATING, JobStatus.FAILED),
        (JobStatus.VALIDATING, JobStatus.INTERRUPTED),
        (JobStatus.FETCHING_METADATA, JobStatus.DOWNLOADING),
        (JobStatus.FETCHING_METADATA, JobStatus.FAILED),
        (JobStatus.FETCHING_METADATA, JobStatus.INTERRUPTED),
        (JobStatus.DOWNLOADING, JobStatus.COMPLETED),
        (JobStatus.DOWNLOADING, JobStatus.FAILED),
        (JobStatus.DOWNLOADING, JobStatus.INTERRUPTED),
    ],
)
def test_every_active_transition_is_allowed(
    database: Database, initial: JobStatus, target: JobStatus
) -> None:
    jobs = JobRepository(database)
    lifecycle = JobLifecycleService(jobs, EventRepository(database))
    job = make_job(database)
    if initial is not JobStatus.CREATED:
        job = lifecycle.transition(job, JobStatus.VALIDATING, JobEventType.VALIDATION_STARTED)
    if initial is JobStatus.FETCHING_METADATA:
        job = lifecycle.transition(
            job, JobStatus.FETCHING_METADATA, JobEventType.METADATA_FETCH_STARTED
        )
    elif initial is JobStatus.DOWNLOADING:
        job = lifecycle.transition(job, JobStatus.DOWNLOADING, JobEventType.DOWNLOAD_STARTED)
    event_type = {
        JobStatus.VALIDATING: JobEventType.VALIDATION_STARTED,
        JobStatus.FETCHING_METADATA: JobEventType.METADATA_FETCH_STARTED,
        JobStatus.DOWNLOADING: JobEventType.DOWNLOAD_STARTED,
        JobStatus.COMPLETED: JobEventType.DOWNLOAD_COMPLETED,
        JobStatus.FAILED: JobEventType.DOWNLOAD_FAILED,
        JobStatus.INTERRUPTED: JobEventType.DOWNLOAD_INTERRUPTED,
    }[target]
    updated = lifecycle.transition(job, target, event_type)
    assert updated.status is target


@pytest.mark.parametrize(
    "status",
    [
        JobStatus.INTERRUPTED,
        JobStatus.COMPLETED,
        JobStatus.FAILED,
        JobStatus.QUEUED,
        JobStatus.PAUSED,
        JobStatus.CANCELLED,
    ],
)
def test_terminal_and_reserved_states_reject_transitions(
    database: Database, status: JobStatus
) -> None:
    jobs = JobRepository(database)
    lifecycle = JobLifecycleService(jobs, EventRepository(database))
    job = replace(make_job(database), status=status)
    with pytest.raises(InvalidStateTransitionError):
        lifecycle.transition(job, JobStatus.DOWNLOADING, JobEventType.DOWNLOAD_STARTED)


def test_transition_and_event_are_atomic(database: Database) -> None:
    jobs = JobRepository(database)
    lifecycle = JobLifecycleService(jobs, EventRepository(database))
    job = make_job(database)
    with pytest.raises(StorageError):
        lifecycle.transition(
            job,
            JobStatus.VALIDATING,
            JobEventType.VALIDATION_STARTED,
            details={"invalid": object()},
        )
    unchanged = jobs.get(job.id)
    assert unchanged is not None
    assert unchanged.status is JobStatus.CREATED
    assert len(EventRepository(database).list_for_job(job.id)) == 1


@pytest.mark.parametrize("operation", ["complete", "fail", "interrupt"])
def test_terminal_transition_rolls_back_when_event_insert_fails(
    database: Database, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    jobs = JobRepository(database)
    events = EventRepository(database)
    lifecycle = JobLifecycleService(jobs, events)
    job = make_job(database)
    job = lifecycle.transition(job, JobStatus.VALIDATING, JobEventType.VALIDATION_STARTED)
    job = lifecycle.transition(job, JobStatus.DOWNLOADING, JobEventType.DOWNLOAD_STARTED)
    original_add = Session.add

    def fail_event_add(session: Session, instance: object, _warn: bool = True) -> None:
        if instance.__class__.__name__ == "JobEventORM":
            raise RuntimeError("simulated event insertion failure")
        original_add(session, instance, _warn)

    monkeypatch.setattr(Session, "add", fail_event_add)
    with pytest.raises(StorageError):
        if operation == "complete":
            lifecycle.complete(job, None)
        elif operation == "fail":
            lifecycle.fail(job, JobErrorCode.UNKNOWN_ERROR, "failed")
        else:
            lifecycle.interrupt(job)
    unchanged = jobs.get(job.id)
    assert unchanged is not None
    assert unchanged.status is JobStatus.DOWNLOADING
    assert len(events.list_for_job(job.id)) == 3


def test_source_fingerprint_and_utc_boundary(database: Database, tmp_path: Path) -> None:
    path = (tmp_path / "Example.TORRENT").resolve()
    submission = prepare_job_submission(str(path), tmp_path / "out")
    assert submission.source_type.value == "file"
    expected = hashlib.sha256(f"torrent_file:{os.path.normcase(str(path))}".encode()).hexdigest()
    assert submission.source_fingerprint == expected
    magnet = prepare_job_submission("  magnet:?xt=urn:btih:abc  ", tmp_path / "out")
    assert (
        magnet.source_fingerprint == hashlib.sha256(b"magnet:magnet:?xt=urn:btih:abc").hexdigest()
    )
    job = make_job(database, str(path))
    assert job.created_at.tzinfo is UTC
    assert job.output_path.is_absolute()


def test_foreign_key_cascade(database: Database) -> None:
    job = make_job(database)
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM download_jobs WHERE id = ?", (job.id,))
        count = connection.exec_driver_sql(
            "SELECT COUNT(*) FROM job_events WHERE job_id = ?", (job.id,)
        ).scalar()
    assert count == 0


def test_all_schema_indexes_and_constraints(database: Database) -> None:
    indexes = {index["name"] for index in inspect(database.engine).get_indexes("download_jobs")}
    assert indexes == {
        "download_jobs_status_idx",
        "download_jobs_created_at_idx",
        "download_jobs_info_hash_v1_idx",
        "download_jobs_info_hash_v2_idx",
        "download_jobs_source_fingerprint_idx",
        "download_jobs_submission_id_uq",
    }
    valid = {
        "id": "constraint-job",
        "source_type": "magnet",
        "source_value": "magnet:?xt=urn:btih:test",
        "source_fingerprint": "a" * 64,
        "output_path": "C:/downloads",
        "status": "created",
        "created_at": 1,
        "updated_at": 1,
    }
    invalid = [
        ("source_type", "invalid"),
        ("status", "invalid"),
        ("wanted_done_bytes", -1),
        ("wanted_total_bytes", -1),
        ("download_rate_bps", -1),
        ("upload_rate_bps", -1),
        ("peer_count", -1),
        ("seed_count", -1),
    ]
    for column, value in invalid:
        with pytest.raises(IntegrityError), database.engine.begin() as connection:
            candidate = {**valid, column: value}
            columns = list(candidate)
            values = list(candidate.values())
            placeholders = ", ".join(f":value_{index}" for index in range(len(values)))
            quoted_columns = ", ".join(columns)
            connection.exec_driver_sql(
                f"INSERT INTO download_jobs ({quoted_columns}) VALUES ({placeholders})",
                {f"value_{index}": item for index, item in enumerate(values)},
            )


def test_health_check_rejects_unknown_revision(database: Database) -> None:
    with database.engine.begin() as connection:
        connection.exec_driver_sql("UPDATE alembic_version SET version_num = 'unknown'")
    with pytest.raises(DatabaseUnavailableError, match="unsupported database revision"):
        database.health_check()


def test_database_bootstrap_failure_prevents_use(tmp_path: Path) -> None:
    parent = tmp_path / "not-a-directory"
    parent.write_text("occupied", encoding="utf-8")
    database = Database(parent / "torrent.db")
    with pytest.raises(DatabaseUnavailableError):
        database.initialize()


def test_concurrent_readers_can_query_during_progress_writes(database: Database) -> None:
    job = make_job(database)
    jobs = JobRepository(database)
    failures: list[BaseException] = []

    def writer() -> None:
        try:
            for value in range(1, 21):
                jobs.update_progress(
                    job.id,
                    DownloadProgress(
                        progress=value / 20,
                        downloaded_bytes=value,
                        total_bytes=20,
                        download_rate=100,
                        upload_rate=0,
                        peers=1,
                        seeds=0,
                        connections=1,
                        state=TorrentState.DOWNLOADING,
                    ),
                )
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=writer)
    thread.start()
    while thread.is_alive():
        jobs.list(limit=10)
    thread.join()
    assert failures == []


def test_invalid_stored_error_code_is_rejected(database: Database) -> None:
    job = make_job(database)
    with database.engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE download_jobs SET error_code = 'NOT_A_CODE' WHERE id = ?", (job.id,)
        )
    with pytest.raises(StorageError, match="unknown stored job error code"):
        JobRepository(database).get(job.id)


def test_repository_write_retries_one_locked_attempt(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = JobRepository(database)
    attempts = 0

    def operation(_: Session) -> int:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OperationalError("database is locked", {}, None)
        return 7

    monkeypatch.setattr("torrent_cli.storage.repositories.base.time.sleep", lambda _: None)
    assert repository._write(operation) == 7
    assert attempts == 2
