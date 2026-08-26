from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from torrent_cli.models.job import JobEvent
from torrent_cli.storage.converters import (
    datetime_to_milliseconds,
    event_details_to_json,
    event_from_orm,
)
from torrent_cli.storage.orm import JobEventORM
from torrent_cli.storage.repositories.base import RepositoryBase


class EventRepository(RepositoryBase):
    def add(self, event: JobEvent) -> JobEvent:
        def operation(db_session: Session) -> JobEvent:
            row = JobEventORM(
                job_id=event.job_id,
                event_type=event.event_type.value,
                from_status=event.from_status.value if event.from_status else None,
                to_status=event.to_status.value if event.to_status else None,
                message=event.message,
                details_json=event_details_to_json(event.details),
                created_at=datetime_to_milliseconds(event.created_at),
            )
            db_session.add(row)
            db_session.flush()
            return event_from_orm(row)

        return self._write(operation)

    def list_for_job(self, job_id: str) -> list[JobEvent]:
        def operation(session: Session) -> list[JobEvent]:
            rows = session.scalars(
                select(JobEventORM)
                .where(JobEventORM.job_id == job_id)
                .order_by(JobEventORM.created_at.asc(), JobEventORM.id.asc())
            ).all()
            return [event_from_orm(row) for row in rows]

        return self._read(operation)
