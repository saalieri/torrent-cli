from __future__ import annotations

from builtins import list as builtin_list
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from torrent_cli.exceptions.storage import (
    AmbiguousJobIdError,
    InvalidStateTransitionError,
    JobNotFoundError,
)
from torrent_cli.models.job import DownloadJob, JobErrorCode, JobEvent, JobStatus
from torrent_cli.models.progress import DownloadProgress
from torrent_cli.models.torrent import TorrentMetadata
from torrent_cli.storage.converters import (
    datetime_to_milliseconds,
    event_details_to_json,
    job_from_orm,
)
from torrent_cli.storage.orm import DownloadJobORM, JobEventORM
from torrent_cli.storage.repositories.base import RepositoryBase

_ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    # A daemon/database failure can occur after durable acceptance but before
    # the first validation tick.  Keep this transition explicit so that such
    # jobs are finalized rather than left transient for startup reconciliation.
    JobStatus.CREATED: frozenset({JobStatus.VALIDATING, JobStatus.FAILED, JobStatus.INTERRUPTED}),
    JobStatus.VALIDATING: frozenset(
        {
            JobStatus.FETCHING_METADATA,
            JobStatus.DOWNLOADING,
            JobStatus.FAILED,
            JobStatus.INTERRUPTED,
        }
    ),
    JobStatus.FETCHING_METADATA: frozenset(
        {JobStatus.DOWNLOADING, JobStatus.FAILED, JobStatus.INTERRUPTED}
    ),
    JobStatus.DOWNLOADING: frozenset(
        {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.INTERRUPTED}
    ),
}


def _check_transition(expected: JobStatus, new_status: JobStatus) -> None:
    if new_status not in _ALLOWED_TRANSITIONS.get(expected, frozenset()):
        raise InvalidStateTransitionError(
            f"invalid job transition: {expected.value} to {new_status.value}"
        )


class JobRepository(RepositoryBase):
    def create(
        self,
        job: DownloadJob,
        event: JobEvent | None = None,
        events: list[JobEvent] | None = None,
    ) -> DownloadJob:
        def operation(session: Session) -> DownloadJob:
            row = self._row_from_job(job)
            session.add(row)
            pending_events = list(events or [])
            if event is not None:
                pending_events.append(event)
            for pending in pending_events:
                if pending.job_id != job.id:
                    raise InvalidStateTransitionError("lifecycle event belongs to another job")
                session.add(self._row_from_event(pending))
            session.flush()
            return job_from_orm(row)

        return self._write(operation)

    def get(self, job_id: str) -> DownloadJob | None:
        return self._read(lambda session: self._get_domain(session, job_id))

    def get_by_identifier(self, identifier: str) -> DownloadJob:
        identifier = identifier.strip().lower()

        def operation(session: Session) -> DownloadJob:
            exact = session.get(DownloadJobORM, identifier)
            if exact is not None:
                return job_from_orm(exact)
            rows = session.scalars(
                select(DownloadJobORM)
                .where(DownloadJobORM.id.startswith(identifier, autoescape=True))
                .order_by(DownloadJobORM.created_at.desc())
            ).all()
            if not rows:
                raise JobNotFoundError(f"no torrent job matches '{identifier}'")
            if len(rows) > 1:
                raise AmbiguousJobIdError(f"job ID prefix is ambiguous: '{identifier}'")
            return job_from_orm(rows[0])

        return self._read(operation)

    def get_by_submission_id(self, submission_id: str) -> DownloadJob | None:
        def operation(session: Session) -> DownloadJob | None:
            row = session.scalar(
                select(DownloadJobORM).where(DownloadJobORM.submission_id == submission_id)
            )
            return job_from_orm(row) if row is not None else None

        return self._read(operation)

    def list(self, status: JobStatus | None = None, limit: int = 50) -> list[DownloadJob]:
        def operation(session: Session) -> list[DownloadJob]:
            query = select(DownloadJobORM).order_by(
                DownloadJobORM.created_at.desc(), DownloadJobORM.id.desc()
            )
            if status is not None:
                query = query.where(DownloadJobORM.status == status.value)
            rows = session.scalars(query.limit(limit)).all()
            return [job_from_orm(row) for row in rows]

        return self._read(operation)

    def list_history(
        self, status: JobStatus | None = None, limit: int = 50
    ) -> builtin_list[DownloadJob]:
        terminal = (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.INTERRUPTED)
        if status is not None and status not in terminal:
            # History is terminal-only at the repository boundary as well as
            # in the CLI/IPC validators.  Returning an empty result avoids a
            # surprising leak of transient jobs to future callers that bypass
            # the command layer.
            return []

        def operation(session: Session) -> list[DownloadJob]:
            query = (
                select(DownloadJobORM)
                .where(
                    DownloadJobORM.status.in_(
                        (status.value,)
                        if status is not None
                        else tuple(item.value for item in terminal)
                    )
                )
                .order_by(DownloadJobORM.updated_at.desc(), DownloadJobORM.id.desc())
            )
            return [job_from_orm(row) for row in session.scalars(query.limit(limit)).all()]

        return self._read(operation)

    def list_transient(self) -> builtin_list[DownloadJob]:
        """Return every job that could have been active in a crashed daemon."""

        transient = tuple(
            status.value
            for status in (
                JobStatus.CREATED,
                JobStatus.VALIDATING,
                JobStatus.FETCHING_METADATA,
                JobStatus.DOWNLOADING,
            )
        )

        def operation(session: Session) -> list[DownloadJob]:
            rows = session.scalars(
                select(DownloadJobORM)
                .where(DownloadJobORM.status.in_(transient))
                .order_by(DownloadJobORM.created_at.asc(), DownloadJobORM.id.asc())
            ).all()
            return [job_from_orm(row) for row in rows]

        return self._read(operation)

    def update_metadata(
        self, job_id: str, metadata: TorrentMetadata, event: JobEvent | None = None
    ) -> DownloadJob:
        def operation(session: Session) -> DownloadJob:
            row = self._require_row(session, job_id)
            now = datetime_to_milliseconds(datetime.now(UTC))
            row.name = metadata.name
            row.info_hash_v1 = metadata.info_hashes.v1
            row.info_hash_v2 = metadata.info_hashes.v2
            row.wanted_total_bytes = metadata.total_size
            row.updated_at = now
            if event is not None:
                if event.job_id != job_id:
                    raise InvalidStateTransitionError("metadata event belongs to another job")
                session.add(self._row_from_event(event))
            session.flush()
            return job_from_orm(row)

        return self._write(operation)

    def update_progress(self, job_id: str, progress: DownloadProgress) -> DownloadJob:
        def operation(session: Session) -> DownloadJob:
            row = self._require_row(session, job_id)
            now = datetime_to_milliseconds(datetime.now(UTC))
            row.wanted_done_bytes = max(progress.downloaded_bytes, 0)
            row.wanted_total_bytes = (
                progress.total_bytes if progress.total_bytes > 0 else row.wanted_total_bytes
            )
            row.download_rate_bps = max(progress.download_rate, 0)
            row.upload_rate_bps = max(progress.upload_rate, 0)
            row.peer_count = max(progress.peers, 0)
            row.seed_count = max(progress.seeds, 0)
            row.updated_at = now
            row.last_progress_at = now
            session.flush()
            return job_from_orm(row)

        return self._write(operation)

    def update_progress_snapshot(self, job_id: str, progress: DownloadProgress) -> DownloadJob:
        return self.update_progress(job_id, progress)

    def transition(
        self,
        job_id: str,
        expected: JobStatus,
        new_status: JobStatus,
        event: JobEvent,
        progress: DownloadProgress | None = None,
    ) -> DownloadJob:
        def operation(session: Session) -> DownloadJob:
            _check_transition(expected, new_status)
            row = self._require_row(session, job_id)
            if row.status != expected.value:
                raise InvalidStateTransitionError(
                    f"job {job_id} is {row.status}, expected {expected.value}"
                )
            row.status = new_status.value
            now = datetime_to_milliseconds(datetime.now(UTC))
            self._apply_progress(row, progress)
            row.updated_at = now
            if new_status in {JobStatus.FETCHING_METADATA, JobStatus.DOWNLOADING}:
                row.started_at = row.started_at or now
            if new_status is JobStatus.COMPLETED:
                row.completed_at = now
                row.error_code = None
                row.error_message = None
                if row.wanted_total_bytes is not None:
                    row.wanted_done_bytes = row.wanted_total_bytes
                row.download_rate_bps = 0
                row.upload_rate_bps = 0
            if event.job_id != job_id:
                raise InvalidStateTransitionError("lifecycle event belongs to another job")
            session.add(self._row_from_event(event))
            session.flush()
            return job_from_orm(row)

        return self._write(operation)

    def transition_state(
        self,
        job_id: str,
        expected: JobStatus,
        new_status: JobStatus,
        event: JobEvent,
        progress: DownloadProgress | None = None,
    ) -> DownloadJob:
        return self.transition(job_id, expected, new_status, event, progress)

    def fail(
        self,
        job_id: str,
        expected: JobStatus,
        error_code: JobErrorCode,
        error_message: str,
        event: JobEvent,
        progress: DownloadProgress | None = None,
    ) -> DownloadJob:
        def operation(session: Session) -> DownloadJob:
            _check_transition(expected, JobStatus.FAILED)
            row = self._require_row(session, job_id)
            if row.status != expected.value:
                raise InvalidStateTransitionError(
                    f"job {job_id} is {row.status}, expected {expected.value}"
                )
            self._apply_progress(row, progress)
            row.status = JobStatus.FAILED.value
            row.error_code = error_code.value
            row.error_message = error_message
            row.updated_at = datetime_to_milliseconds(datetime.now(UTC))
            if event.job_id != job_id:
                raise InvalidStateTransitionError("failure event belongs to another job")
            session.add(self._row_from_event(event))
            session.flush()
            return job_from_orm(row)

        return self._write(operation)

    def interrupt(
        self,
        job_id: str,
        expected: JobStatus,
        event: JobEvent,
        progress: DownloadProgress | None = None,
    ) -> DownloadJob:
        def operation(session: Session) -> DownloadJob:
            _check_transition(expected, JobStatus.INTERRUPTED)
            row = self._require_row(session, job_id)
            if row.status != expected.value:
                raise InvalidStateTransitionError(
                    f"job {job_id} is {row.status}, expected {expected.value}"
                )
            self._apply_progress(row, progress)
            row.status = JobStatus.INTERRUPTED.value
            row.updated_at = datetime_to_milliseconds(datetime.now(UTC))
            if event.job_id != job_id:
                raise InvalidStateTransitionError("interruption event belongs to another job")
            session.add(self._row_from_event(event))
            session.flush()
            return job_from_orm(row)

        return self._write(operation)

    def _get_domain(self, session: Session, job_id: str) -> DownloadJob | None:
        row = session.get(DownloadJobORM, job_id)
        return job_from_orm(row) if row is not None else None

    def _require_row(self, session: Session, job_id: str) -> DownloadJobORM:
        row = session.get(DownloadJobORM, job_id)
        if row is None:
            raise JobNotFoundError(f"no torrent job matches '{job_id}'")
        return row

    @staticmethod
    def _row_from_job(job: DownloadJob) -> DownloadJobORM:
        return DownloadJobORM(
            id=job.id,
            source_type=job.source_type.storage_value,
            submission_id=job.submission_id,
            source_value=job.source_value,
            source_fingerprint=job.source_fingerprint,
            output_path=str(job.output_path),
            status=job.status.value,
            name=job.name,
            info_hash_v1=job.info_hash_v1,
            info_hash_v2=job.info_hash_v2,
            wanted_total_bytes=job.wanted_total_bytes,
            wanted_done_bytes=job.wanted_done_bytes,
            download_rate_bps=job.download_rate_bps,
            upload_rate_bps=job.upload_rate_bps,
            peer_count=job.peer_count,
            seed_count=job.seed_count,
            error_code=job.error_code.value if job.error_code is not None else None,
            error_message=job.error_message,
            created_at=datetime_to_milliseconds(job.created_at),
            updated_at=datetime_to_milliseconds(job.updated_at),
            started_at=(datetime_to_milliseconds(job.started_at) if job.started_at else None),
            completed_at=(datetime_to_milliseconds(job.completed_at) if job.completed_at else None),
            last_progress_at=(
                datetime_to_milliseconds(job.last_progress_at) if job.last_progress_at else None
            ),
        )

    @staticmethod
    def _row_from_event(event: JobEvent) -> JobEventORM:
        return JobEventORM(
            id=event.id if event.id else None,
            job_id=event.job_id,
            event_type=event.event_type.value,
            from_status=event.from_status.value if event.from_status else None,
            to_status=event.to_status.value if event.to_status else None,
            message=event.message,
            details_json=event_details_to_json(event.details),
            created_at=datetime_to_milliseconds(event.created_at),
        )

    @staticmethod
    def _apply_progress(row: DownloadJobORM, progress: DownloadProgress | None) -> None:
        if progress is None:
            return
        row.wanted_done_bytes = max(progress.downloaded_bytes, 0)
        if progress.total_bytes > 0:
            row.wanted_total_bytes = progress.total_bytes
        row.download_rate_bps = max(progress.download_rate, 0)
        row.upload_rate_bps = max(progress.upload_rate, 0)
        row.peer_count = max(progress.peers, 0)
        row.seed_count = max(progress.seeds, 0)
        row.last_progress_at = datetime_to_milliseconds(datetime.now(UTC))
