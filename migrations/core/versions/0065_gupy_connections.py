"""Persist one isolated Gupy integration per candidate and environment."""

import sqlalchemy as sa
from alembic import op

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def integration_key():
    return (
        sa.Column("candidate_id", sa.BigInteger(), primary_key=True),
        sa.Column("environment", sa.String(32), primary_key=True),
    )


def connection_fk():
    return sa.ForeignKeyConstraint(
        ["candidate_id", "environment"],
        ["candidate_gupy_connections.candidate_id", "candidate_gupy_connections.environment"],
        ondelete="CASCADE",
    )


def upgrade():
    op.create_table(
        "candidate_gupy_connections",
        *integration_key(),
        sa.ForeignKeyConstraint(["candidate_id"], ["candidates.id"], ondelete="CASCADE"),
        sa.Column("profile_id", sa.String(36), nullable=False, unique=True),
        sa.Column(
            "mailbox_id", sa.BigInteger(), sa.ForeignKey("candidate_mailboxes.id"), unique=True
        ),
        sa.Column("generation", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("fence", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("lease_owner", sa.String(36)),
        sa.Column("lease_operation", sa.String(16)),
        sa.Column("lease_expires_at", sa.DateTime()),
        sa.Column("authorized_at", sa.DateTime()),
        sa.Column("provisioning_status", sa.String(32), nullable=False),
        sa.Column("requirements", sa.JSON(), nullable=False),
        sa.Column("account_status", sa.String(32), nullable=False),
        sa.Column("provider_account_id", sa.String(191)),
        sa.Column("email_verified_at", sa.DateTime()),
        sa.Column("submission_started_at", sa.DateTime()),
        sa.Column("confirmation_message_id", sa.String(191)),
        sa.Column("session_status", sa.String(32), nullable=False),
        sa.Column("last_authenticated_at", sa.DateTime()),
        sa.Column("status_reason", sa.String(128)),
        sa.Column("desired_revision", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("applied_revision", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("managed_profile", sa.JSON()),
        sa.Column("pending_profile", sa.JSON()),
        sa.Column("identity_fingerprint", sa.String(64)),
        sa.Column("data_fingerprint", sa.String(64)),
        sa.UniqueConstraint("environment", "provider_account_id", name="uq_gupy_provider_account"),
        sa.UniqueConstraint(
            "environment", "confirmation_message_id", name="uq_gupy_confirmation_message"
        ),
    )
    op.create_table(
        "candidate_gupy_enrollment_data",
        *integration_key(),
        connection_fk(),
        sa.Column("country_of_origin", sa.String(2)),
        sa.Column("birth_date", sa.Date()),
        sa.Column("city", sa.String(150)),
        sa.Column("state", sa.String(2)),
        sa.Column("postal_code", sa.String(8)),
        sa.Column("street", sa.String(255)),
        sa.Column("street_number", sa.String(32)),
        sa.Column("address_complement", sa.String(255)),
        sa.Column("share_disability", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "candidate_gupy_credentials",
        *integration_key(),
        connection_fk(),
        sa.Column("ciphertext", sa.Text(), nullable=False),
    )


def downgrade():
    raise RuntimeError(
        "Keep candidate integration data and credential records when rolling back code"
    )
