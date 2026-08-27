from __future__ import annotations

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


JOB_STATUSES = (
    "created",
    "validating",
    "fetching_metadata",
    "downloading",
    "interrupted",
    "completed",
    "failed",
    "queued",
    "paused",
    "cancelled",
)


class DownloadJobORM(Base):
    __tablename__ = "download_jobs"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('torrent_file', 'magnet')", name="ck_download_jobs_source_type"
        ),
        CheckConstraint(
            "status IN ('created', 'validating', 'fetching_metadata', 'downloading', "
            "'interrupted', 'completed', 'failed', 'queued', 'paused', 'cancelled')",
            name="ck_download_jobs_status",
        ),
        CheckConstraint("wanted_done_bytes >= 0", name="ck_download_jobs_done_nonnegative"),
        CheckConstraint(
            "wanted_total_bytes IS NULL OR wanted_total_bytes >= 0",
            name="ck_download_jobs_total_nonnegative",
        ),
        CheckConstraint(
            "download_rate_bps >= 0", name="ck_download_jobs_download_rate_nonnegative"
        ),
        CheckConstraint("upload_rate_bps >= 0", name="ck_download_jobs_upload_rate_nonnegative"),
        CheckConstraint("peer_count >= 0", name="ck_download_jobs_peer_count_nonnegative"),
        CheckConstraint("seed_count >= 0", name="ck_download_jobs_seed_count_nonnegative"),
        Index("download_jobs_status_idx", "status"),
        Index("download_jobs_created_at_idx", "created_at"),
        Index("download_jobs_info_hash_v1_idx", "info_hash_v1"),
        Index("download_jobs_info_hash_v2_idx", "info_hash_v2"),
        Index("download_jobs_source_fingerprint_idx", "source_fingerprint"),
        Index(
            "download_jobs_submission_id_uq",
            "submission_id",
            unique=True,
            sqlite_where=text("submission_id IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    submission_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_value: Mapped[str] = mapped_column(Text, nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    output_path: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    info_hash_v1: Mapped[str | None] = mapped_column(String(64), nullable=True)
    info_hash_v2: Mapped[str | None] = mapped_column(String(64), nullable=True)
    wanted_total_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    wanted_done_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    download_rate_bps: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    upload_rate_bps: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    peer_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    seed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    started_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    completed_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_progress_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    events: Mapped[list[JobEventORM]] = relationship(
        back_populates="job", cascade="all, delete-orphan", passive_deletes=True
    )


class JobEventORM(Base):
    __tablename__ = "job_events"
    __table_args__ = (Index("job_events_job_created_idx", "job_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("download_jobs.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    details_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)

    job: Mapped[DownloadJobORM] = relationship(back_populates="events")
