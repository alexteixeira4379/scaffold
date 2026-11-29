"""Fenced Gupy account access shared by enrollment, synchronization and applications."""

import os
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import or_, select, update

from scaffold.linkedin_profiles import ProfileBlockedError, ProfileBusyError, ProfileLeaseLostError
from scaffold.messaging.domain import emit
from scaffold.models.email import CandidateMailbox
from scaffold.models.gupy_connection import GupyConnection, GupyCredential

ACCOUNT_REQUESTED = "gupy.account.requested"
PROFILE_REQUESTED = "gupy.profile.sync.requested"
INTEGRATION_READY = "gupy.integration.ready"

_STATE_FIELDS = {
    "mailbox_id",
    "account_status",
    "provider_account_id",
    "email_verified_at",
    "submission_started_at",
    "confirmation_message_id",
    "session_status",
    "last_authenticated_at",
    "status_reason",
    "applied_revision",
    "managed_profile",
    "pending_profile",
}


def utcnow():
    return datetime.now(UTC).replace(tzinfo=None)


def gupy_environment():
    environment = os.getenv("GUPY_INTEGRATION_ENVIRONMENT") or os.getenv(
        "EMAIL_ENVIRONMENT", "test"
    )
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", environment):
        raise ValueError("gupy_environment_invalid")
    return environment


def gupy_integration_enabled():
    return os.getenv("GUPY_INTEGRATION_ENABLED", "false").lower() in {"1", "true", "yes"}


def account_available(row):
    return bool(
        row is not None
        and row.authorized_at is not None
        and row.provisioning_status == "ready"
        and row.account_status == "validated"
        and row.email_verified_at is not None
        and row.session_status == "available"
        and row.last_authenticated_at is not None
        and row.mailbox_id
        and row.provider_account_id
    )


def is_ready(connection):
    return bool(
        account_available(connection)
        and connection.desired_revision > 0
        and connection.applied_revision == connection.desired_revision
    )


async def owned_mailbox(session, connection, mailbox_id=None):
    box = (
        await session.get(CandidateMailbox, mailbox_id or connection.mailbox_id)
        if (mailbox_id or connection.mailbox_id)
        else None
    )
    if (
        box
        and box.candidate_id == connection.candidate_id
        and box.environment == connection.environment
        and box.status == "active"
        and box.deactivated_at is None
    ):
        return box
    return None


async def connection_ready(session, candidate_id, environment=None, *, lock=False):
    row = await session.get(
        GupyConnection,
        (candidate_id, environment or gupy_environment()),
        with_for_update=lock,
        populate_existing=lock,
    )
    return is_ready(row) and await owned_mailbox(session, row) is not None


async def publish_connection(session, row, name, *, source, attempt=None):
    return await emit(
        session,
        source,
        name,
        row.candidate_id,
        {
            "environment": row.environment,
            "generation": row.generation,
            "revision": row.desired_revision,
        },
        aggregate=f"gupy:{row.environment}:{row.candidate_id}",
        key=f"{name}:{row.profile_id}:{row.generation}:{row.desired_revision}:{attempt or 'initial'}",
    )


@dataclass(frozen=True)
class GupyLease:
    candidate_id: int
    environment: str
    profile_id: str
    generation: int
    fence: int
    owner: str
    expires_at: datetime
    operation: str


class GupyConnectionStore:
    def __init__(self, session_factory=None, environment=None):
        if session_factory is None:
            from scaffold.db.session import get_session_factory

            session_factory = get_session_factory()
        self.factory = session_factory
        self.environment = environment or gupy_environment()

    async def get(self, candidate_id):
        async with self.factory() as session:
            return await session.get(GupyConnection, (candidate_id, self.environment))

    async def acquire(self, candidate_id, *, operation, ttl_s):
        if operation not in {"account", "login", "sync", "apply", "receipt"} or ttl_s <= 0:
            raise ValueError("gupy_lease_invalid")
        async with self.factory() as session, session.begin():
            row = await session.get(
                GupyConnection, (candidate_id, self.environment), with_for_update=True
            )
            if row is None or row.authorized_at is None or row.provisioning_status != "ready":
                raise ProfileBlockedError("gupy_integration_not_eligible")
            if operation in {"apply", "receipt"} and not is_ready(row):
                raise ProfileBlockedError("gupy_integration_not_ready")
            if operation == "sync" and not account_available(row):
                raise ProfileBlockedError("gupy_account_unavailable")
            if row.mailbox_id is not None and await owned_mailbox(session, row) is None:
                raise ProfileBlockedError("gupy_mailbox_unavailable")
            now = utcnow()
            owner, expires = str(uuid4()), now + timedelta(seconds=ttl_s)
            # Atomic even on SQLite, where SELECT FOR UPDATE is not supported.
            result = await session.execute(
                update(GupyConnection)
                .where(
                    GupyConnection.candidate_id == candidate_id,
                    GupyConnection.environment == self.environment,
                    GupyConnection.generation == row.generation,
                    GupyConnection.fence == row.fence,
                    GupyConnection.authorized_at.is_not(None),
                    GupyConnection.provisioning_status == "ready",
                    or_(
                        GupyConnection.lease_owner.is_(None), GupyConnection.lease_expires_at <= now
                    ),
                )
                .values(
                    lease_owner=owner,
                    lease_operation=operation,
                    lease_expires_at=expires,
                    fence=GupyConnection.fence + 1,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise ProfileBusyError("gupy_profile_busy")
            return GupyLease(
                candidate_id,
                self.environment,
                row.profile_id,
                row.generation,
                row.fence + 1,
                owner,
                expires,
                operation,
            )

    async def rotate(self, lease, *, ttl_s):
        """Advance the broker fence after confirmed close, without releasing ownership."""
        if ttl_s <= 0:
            raise ValueError("gupy_lease_invalid")
        async with self.factory() as session, session.begin():
            await self._row(session, lease, lock=True)
            expires = utcnow() + timedelta(seconds=ttl_s)
            result = await session.execute(
                update(GupyConnection)
                .where(*self._conditions(lease))
                .values(fence=GupyConnection.fence + 1, lease_expires_at=expires)
            )
            if result.rowcount != 1:
                raise ProfileLeaseLostError("gupy_profile_lease_lost")
            return replace(lease, fence=lease.fence + 1, expires_at=expires)

    def _conditions(self, lease):
        if lease.environment != self.environment:
            raise ProfileLeaseLostError("gupy_environment_mismatch")
        return (
            GupyConnection.candidate_id == lease.candidate_id,
            GupyConnection.environment == lease.environment,
            GupyConnection.profile_id == lease.profile_id,
            GupyConnection.generation == lease.generation,
            GupyConnection.fence == lease.fence,
            GupyConnection.lease_owner == lease.owner,
            GupyConnection.lease_expires_at > utcnow(),
        )

    async def _row(self, session, lease, *, lock=False, allow_ineligible=False):
        query = select(GupyConnection).where(*self._conditions(lease))
        row = await session.scalar(query.with_for_update() if lock else query)
        if row is None or row.authorized_at is None:
            raise ProfileLeaseLostError("gupy_profile_lease_lost")
        if row.provisioning_status != "ready" and not allow_ineligible:
            raise ProfileBlockedError("gupy_integration_not_eligible")
        return row

    async def assert_lease(self, lease, *, require_available=True):
        async with self.factory() as session:
            row = await self._row(session, lease)
            available = account_available(row) if lease.operation == "sync" else is_ready(row)
            if require_available and (not available or await owned_mailbox(session, row) is None):
                raise ProfileBlockedError("gupy_integration_not_ready")
            return row

    async def get_credential(self, lease):
        if lease.operation not in {"account", "login"}:
            raise ProfileBlockedError("gupy_credential_scope")
        async with self.factory() as session:
            row = await self._row(session, lease)
            if row.mailbox_id is None or await owned_mailbox(session, row) is None:
                raise ProfileBlockedError("gupy_mailbox_unavailable")
            return await session.scalar(
                select(GupyCredential.ciphertext).where(
                    GupyCredential.candidate_id == row.candidate_id,
                    GupyCredential.environment == row.environment,
                )
            )

    async def _apply_values(self, session, row, lease, values):
        cipher = values.pop("credential_ciphertext", None)
        if set(values) - _STATE_FIELDS:
            raise ValueError("gupy_state_fields_invalid")
        profile_fields = {"applied_revision", "managed_profile", "pending_profile"}
        if profile_fields & values.keys() and lease.operation != "sync":
            raise ProfileBlockedError("gupy_profile_update_scope")
        if set(values) - {
            *profile_fields,
            "status_reason",
            "session_status",
        } and lease.operation not in {"account", "login"}:
            raise ProfileBlockedError("gupy_account_update_scope")
        if "applied_revision" in values and (
            not row.applied_revision <= values["applied_revision"] <= row.desired_revision
        ):
            raise ValueError("gupy_applied_revision_invalid")
        for immutable in (
            "provider_account_id",
            "mailbox_id",
            "submission_started_at",
            "confirmation_message_id",
        ):
            if getattr(row, immutable) is not None and values.get(
                immutable, getattr(row, immutable)
            ) != getattr(row, immutable):
                raise ProfileBlockedError("gupy_identity_change_requires_rebinding")
        mailbox_id = values.get("mailbox_id", row.mailbox_id)
        if mailbox_id and await owned_mailbox(session, row, mailbox_id) is None:
            raise ProfileBlockedError("gupy_mailbox_binding_mismatch")
        account = values.get("account_status", row.account_status)
        state = values.get("session_status", row.session_status)
        if account not in {"pending", "created", "validated", "link_required"}:
            raise ValueError("gupy_account_status_invalid")
        if state not in {"unavailable", "available"}:
            raise ValueError("gupy_session_status_invalid")
        if (
            "session_status" in values
            and state == "available"
            and lease.operation not in {"account", "login"}
        ):
            raise ProfileBlockedError("gupy_authentication_scope")
        if account == "validated" and (
            not mailbox_id
            or not values.get("provider_account_id", row.provider_account_id)
            or values.get("email_verified_at", row.email_verified_at) is None
        ):
            raise ValueError("gupy_account_validation_incomplete")
        if state == "available" and (
            account != "validated"
            or values.get("last_authenticated_at", row.last_authenticated_at) is None
        ):
            raise ValueError("gupy_authentication_incomplete")
        if cipher is not None:
            if lease.operation not in {"account", "login"} or not mailbox_id or not cipher:
                raise ProfileBlockedError("gupy_credential_scope")
            await session.merge(
                GupyCredential(
                    candidate_id=row.candidate_id, environment=row.environment, ciphertext=cipher
                )
            )
        for field, value in values.items():
            setattr(row, field, value)

    async def update(self, lease, **values):
        async with self.factory() as session, session.begin():
            row = await self._row(session, lease, lock=True)
            await self._apply_values(session, row, lease, values)

    async def _publish_acquired_state(
        self,
        session,
        row,
        lease,
        *,
        schedule_account=False,
        retry_sync=False,
        source="login-bridge",
    ):
        if row.provisioning_status != "ready" or row.authorized_at is None:
            return
        if schedule_account:
            await publish_connection(
                session, row, ACCOUNT_REQUESTED, source=source, attempt=lease.fence
            )
        elif account_available(row) and await owned_mailbox(session, row) is not None:
            if is_ready(row) and lease.operation in {"account", "login", "sync"}:
                await publish_connection(
                    session, row, INTEGRATION_READY, source=source, attempt=lease.fence
                )
            elif row.desired_revision > row.applied_revision and (
                lease.operation in {"login", "account"} or retry_sync
            ):
                await publish_connection(
                    session, row, PROFILE_REQUESTED, source=source, attempt=lease.fence
                )

    async def finish(self, lease, *, schedule_account=False, retry_sync=False, **values):
        """Publish follow-up work only after the caller confirms browser close."""
        async with self.factory() as session, session.begin():
            row = await self._row(session, lease, lock=True, allow_ineligible=not values)
            completed_revision = "applied_revision" in values
            if values:
                await self._apply_values(session, row, lease, values)
            row.lease_owner = row.lease_operation = row.lease_expires_at = None
            await self._publish_acquired_state(
                session,
                row,
                lease,
                schedule_account=schedule_account,
                retry_sync=retry_sync or completed_revision,
            )
            return True

    async def release(self, lease, *, emit_available=False):
        try:
            if emit_available and lease.operation in {"account", "login", "sync"}:
                return await self.finish(lease)
            async with self.factory() as session, session.begin():
                row = await self._row(session, lease, lock=True, allow_ineligible=True)
                row.lease_owner = row.lease_operation = row.lease_expires_at = None
                return True
        except ProfileLeaseLostError:
            return False

    async def mark_unavailable(self, lease, reason):
        async with self.factory() as session, session.begin():
            row = await self._row(session, lease, lock=True, allow_ineligible=True)
            row.session_status, row.status_reason = "unavailable", reason
            if row.account_status == "validated" and row.provisioning_status == "ready":
                source = (
                    "ats-application-worker"
                    if lease.operation in {"apply", "receipt"}
                    else "login-bridge"
                )
                await publish_connection(
                    session, row, ACCOUNT_REQUESTED, source=source, attempt=lease.fence
                )

    async def mark_identity_mismatch(self, lease):
        """Park a verified conflicting identity without reopening that profile."""
        if lease.operation not in {"apply", "receipt"}:
            raise ProfileBlockedError("gupy_identity_review_scope")
        async with self.factory() as session, session.begin():
            row = await self._row(session, lease, lock=True, allow_ineligible=True)
            row.session_status = "unavailable"
            row.account_status = "link_required"
            row.status_reason = "gupy_account_identity_mismatch"
