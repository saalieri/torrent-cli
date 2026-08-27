"""Add idempotent daemon submission IDs.

Revision ID: 0002_add_submission_id
Revises: 0001_create_download_jobs
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_add_submission_id"
down_revision = "0001_create_download_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("download_jobs", sa.Column("submission_id", sa.String(length=36), nullable=True))
    op.create_index(
        "download_jobs_submission_id_uq",
        "download_jobs",
        ["submission_id"],
        unique=True,
        sqlite_where=sa.text("submission_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("download_jobs_submission_id_uq", table_name="download_jobs")
    op.drop_column("download_jobs", "submission_id")
