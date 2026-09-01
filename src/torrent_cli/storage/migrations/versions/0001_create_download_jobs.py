"""create persistent download jobs

Revision ID: 0001_create_download_jobs
Revises:
Create Date: 2026-08-26
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_create_download_jobs"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "download_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_value", sa.Text(), nullable=False),
        sa.Column("source_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("output_path", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("info_hash_v1", sa.String(length=64), nullable=True),
        sa.Column("info_hash_v2", sa.String(length=64), nullable=True),
        sa.Column("wanted_total_bytes", sa.BigInteger(), nullable=True),
        sa.Column("wanted_done_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("download_rate_bps", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("upload_rate_bps", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("peer_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("seed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
        sa.Column("started_at", sa.BigInteger(), nullable=True),
        sa.Column("completed_at", sa.BigInteger(), nullable=True),
        sa.Column("last_progress_at", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "source_type IN ('torrent_file', 'magnet')", name="ck_download_jobs_source_type"
        ),
        sa.CheckConstraint(
            "status IN ('created', 'validating', 'fetching_metadata', 'downloading', "
            "'interrupted', 'completed', 'failed', 'queued', 'paused', 'cancelled')",
            name="ck_download_jobs_status",
        ),
        sa.CheckConstraint("wanted_done_bytes >= 0", name="ck_download_jobs_done_nonnegative"),
        sa.CheckConstraint(
            "wanted_total_bytes IS NULL OR wanted_total_bytes >= 0",
            name="ck_download_jobs_total_nonnegative",
        ),
        sa.CheckConstraint(
            "download_rate_bps >= 0", name="ck_download_jobs_download_rate_nonnegative"
        ),
        sa.CheckConstraint("upload_rate_bps >= 0", name="ck_download_jobs_upload_rate_nonnegative"),
        sa.CheckConstraint("peer_count >= 0", name="ck_download_jobs_peer_count_nonnegative"),
        sa.CheckConstraint("seed_count >= 0", name="ck_download_jobs_seed_count_nonnegative"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("download_jobs_status_idx", "download_jobs", ["status"])
    op.create_index("download_jobs_created_at_idx", "download_jobs", ["created_at"])
    op.create_index("download_jobs_info_hash_v1_idx", "download_jobs", ["info_hash_v1"])
    op.create_index("download_jobs_info_hash_v2_idx", "download_jobs", ["info_hash_v2"])
    op.create_index("download_jobs_source_fingerprint_idx", "download_jobs", ["source_fingerprint"])

    op.create_table(
        "job_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("from_status", sa.String(length=32), nullable=True),
        sa.Column("to_status", sa.String(length=32), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("details_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["download_jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("job_events_job_created_idx", "job_events", ["job_id", "created_at"])


def downgrade() -> None:
    op.drop_index("job_events_job_created_idx", table_name="job_events")
    op.drop_table("job_events")
    op.drop_index("download_jobs_source_fingerprint_idx", table_name="download_jobs")
    op.drop_index("download_jobs_info_hash_v2_idx", table_name="download_jobs")
    op.drop_index("download_jobs_info_hash_v1_idx", table_name="download_jobs")
    op.drop_index("download_jobs_created_at_idx", table_name="download_jobs")
    op.drop_index("download_jobs_status_idx", table_name="download_jobs")
    op.drop_table("download_jobs")
