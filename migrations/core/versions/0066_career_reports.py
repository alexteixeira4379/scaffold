"""Transactional pending work and incremental career reports."""

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import LONGBLOB
from alembic import op

revision = "0066"
down_revision = "0065"
branch_labels = depends_on = None


def owned():
    return sa.Column(
        "candidate_id",
        sa.BigInteger(),
        sa.ForeignKey("candidates.id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    )


def key(name):
    return sa.Column(name, sa.BigInteger(), primary_key=True)


def upgrade():
    op.create_table(
        "career_pending",
        owned(),
        key("target_id"),
        key("job_id"),
        sa.Column("token", sa.String(32), nullable=False),
    )
    op.create_table(
        "career_processing_state",
        owned(),
        sa.Column("progress", sa.JSON(), nullable=False),
        sa.Column("published", sa.Date()),
        sa.Column("report", sa.JSON()),
    )
    op.create_table(
        "career_job_insights",
        owned(),
        key("target_id"),
        key("job_id"),
        sa.Column("bucket", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    op.create_index(
        "ix_career_bucket", "career_job_insights", ["candidate_id", "target_id", "bucket", "day"]
    )
    op.create_table(
        "career_reports",
        owned(),
        key("target_id"),
        sa.Column("bucket", sa.Integer(), primary_key=True),
        sa.Column("expires", sa.Date(), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("payload", sa.LargeBinary().with_variant(LONGBLOB(), "mysql"), nullable=False),
    )
    op.create_table(
        "career_daily_metrics",
        owned(),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("totals", sa.JSON(), nullable=False),
    )


def downgrade():
    for name in (
        "career_daily_metrics",
        "career_reports",
        "career_job_insights",
        "career_processing_state",
        "career_pending",
    ):
        op.drop_table(name)
