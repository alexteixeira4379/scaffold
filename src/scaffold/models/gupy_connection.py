"""Candidate-owned Gupy connection, enrollment inputs and protected credentials."""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from scaffold.base import CoreBase


class GupyConnection(CoreBase):
    __tablename__ = "candidate_gupy_connections"
    __table_args__ = (
        UniqueConstraint("environment", "provider_account_id", name="uq_gupy_provider_account"),
        UniqueConstraint(
            "environment", "confirmation_message_id", name="uq_gupy_confirmation_message"
        ),
    )

    candidate_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("candidates.id", ondelete="CASCADE"), primary_key=True
    )
    environment: Mapped[str] = mapped_column(String(32), primary_key=True)
    profile_id: Mapped[str] = mapped_column(String(36), unique=True)
    mailbox_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("candidate_mailboxes.id"), unique=True
    )
    generation: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    fence: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    lease_owner: Mapped[str | None] = mapped_column(String(36))
    lease_operation: Mapped[str | None] = mapped_column(String(16))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime)

    authorized_at: Mapped[datetime | None] = mapped_column(DateTime)
    provisioning_status: Mapped[str] = mapped_column(String(32), default="required_data_missing")
    requirements: Mapped[list[str]] = mapped_column(JSON, default=list)
    account_status: Mapped[str] = mapped_column(String(32), default="pending")
    provider_account_id: Mapped[str | None] = mapped_column(String(191))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    submission_started_at: Mapped[datetime | None] = mapped_column(DateTime)
    confirmation_message_id: Mapped[str | None] = mapped_column(String(191))
    session_status: Mapped[str] = mapped_column(String(32), default="unavailable")
    last_authenticated_at: Mapped[datetime | None] = mapped_column(DateTime)
    status_reason: Mapped[str | None] = mapped_column(String(128))

    desired_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    applied_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    managed_profile: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    pending_profile: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    identity_fingerprint: Mapped[str | None] = mapped_column(String(64))
    data_fingerprint: Mapped[str | None] = mapped_column(String(64))


class GupyEnrollmentData(CoreBase):
    __tablename__ = "candidate_gupy_enrollment_data"
    __table_args__ = (
        ForeignKeyConstraint(
            ["candidate_id", "environment"],
            ["candidate_gupy_connections.candidate_id", "candidate_gupy_connections.environment"],
            ondelete="CASCADE",
        ),
    )

    candidate_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    environment: Mapped[str] = mapped_column(String(32), primary_key=True)
    country_of_origin: Mapped[str | None] = mapped_column(String(2))
    birth_date: Mapped[date | None] = mapped_column(Date)
    city: Mapped[str | None] = mapped_column(String(150))
    state: Mapped[str | None] = mapped_column(String(2))
    postal_code: Mapped[str | None] = mapped_column(String(8))
    street: Mapped[str | None] = mapped_column(String(255))
    street_number: Mapped[str | None] = mapped_column(String(32))
    address_complement: Mapped[str | None] = mapped_column(String(255))
    share_disability: Mapped[bool] = mapped_column(Boolean, default=False)


class GupyCredential(CoreBase):
    __tablename__ = "candidate_gupy_credentials"
    __table_args__ = (
        ForeignKeyConstraint(
            ["candidate_id", "environment"],
            ["candidate_gupy_connections.candidate_id", "candidate_gupy_connections.environment"],
            ondelete="CASCADE",
        ),
    )

    candidate_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    environment: Mapped[str] = mapped_column(String(32), primary_key=True)
    ciphertext: Mapped[str] = mapped_column(Text)
