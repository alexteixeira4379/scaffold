"""Exercise Gupy state transitions using the actual database and outbox."""

from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.mysql import ENUM
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from scaffold.gupy_connections import (
    ACCOUNT_REQUESTED,
    INTEGRATION_READY,
    PROFILE_REQUESTED,
    GupyConnectionStore,
    connection_ready,
    gupy_environment,
    utcnow,
)
from scaffold.gupy_enrollment import (
    gupy_profile_snapshot,
    refresh_gupy_enrollment,
    save_gupy_enrollment,
)
from scaffold.linkedin_profiles import ProfileBlockedError, ProfileBusyError, ProfileLeaseLostError
from scaffold.models.candidate.candidate_application_data import CandidateApplicationData
from scaffold.models.candidate.candidates import Candidate
from scaffold.models.domain_delivery import DomainOutbox, DomainProjection
from scaffold.models.email import CandidateMailbox
from scaffold.models.gupy_connection import GupyConnection, GupyCredential, GupyEnrollmentData
from scaffold.models.resume.resume_build_sessions import ResumeBuildSession
from scaffold.models.resume.resume_profile_education import ResumeProfileEducation
from scaffold.models.resume.resume_profile_experiences import ResumeProfileExperience
from scaffold.models.resume.resume_profile_languages import ResumeProfileLanguage
from scaffold.models.resume.resume_profiles import ResumeProfile

INPUTS = {
    "country_of_origin": "BR",
    "birth_date": date(1992, 1, 1),
    "city": "São Paulo",
    "state": "SP",
    "postal_code": "01234000",
    "street": "Rua Exemplo",
    "street_number": "10",
}


@compiles(ENUM, "sqlite")
def enum_sqlite(type_, compiler, **kw):
    return "VARCHAR(255)"


@pytest.fixture
async def factory(tmp_path, monkeypatch):
    monkeypatch.setenv("GUPY_INTEGRATION_ENABLED", "true")
    monkeypatch.setenv("EMAIL_ENVIRONMENT", "test")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/gupy.db")
    models = (
        Candidate,
        CandidateApplicationData,
        CandidateMailbox,
        DomainProjection,
        DomainOutbox,
        ResumeProfile,
        ResumeBuildSession,
        ResumeProfileEducation,
        ResumeProfileExperience,
        ResumeProfileLanguage,
        GupyConnection,
        GupyCredential,
        GupyEnrollmentData,
    )
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda c: Candidate.metadata.create_all(c, tables=[m.__table__ for m in models])
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session, session.begin():
        session.add_all(
            [
                Candidate(id=1, full_name="Pessoa Um", phone="+5511987654321"),
                Candidate(id=2, full_name="Pessoa Dois", phone="+5511987654322"),
                CandidateApplicationData(
                    id=1,
                    candidate_id=1,
                    cpf="52998224725",
                    disability_status="Sim",
                    disability_types="Auditiva",
                ),
                ResumeProfile(
                    id=1,
                    candidate_id=1,
                    headline="Analista",
                    summary="Histórico",
                    source="direct_api",
                ),
                CandidateMailbox(
                    id=1,
                    candidate_id=1,
                    environment="test",
                    address="one@example.test",
                    resend_account_id="test",
                ),
                CandidateMailbox(
                    id=2,
                    candidate_id=2,
                    environment="test",
                    address="two@example.test",
                    resend_account_id="test",
                ),
                CandidateMailbox(
                    id=3,
                    candidate_id=1,
                    environment="other",
                    address="other@example.test",
                    resend_account_id="test",
                ),
            ]
        )
    yield factory
    await engine.dispose()


def test_gupy_uses_the_email_mailbox_namespace(monkeypatch):
    monkeypatch.setenv("EMAIL_ENVIRONMENT", "prod-mail")
    assert gupy_environment() == "prod-mail"
    monkeypatch.delenv("EMAIL_ENVIRONMENT")
    assert gupy_environment() == "test"


async def events(factory):
    async with factory() as session:
        return list(await session.scalars(select(DomainOutbox).order_by(DomainOutbox.id)))


async def allow(factory, *, complete=True):
    async with factory() as session, session.begin():
        if complete:
            session.add(
                DomainProjection(
                    consumer="candidate.registration",
                    aggregate="candidate:1",
                    version=1,
                    data={"resume": True},
                )
            )
        return await save_gupy_enrollment(session, 1, authorized=True, fields=INPUTS)


async def validate(store):
    lease = await store.acquire(1, operation="login", ttl_s=120)
    await store.update(lease, mailbox_id=1, credential_ciphertext="encrypted-for-test")
    await store.finish(
        lease,
        provider_account_id="provider-account-1",
        account_status="validated",
        email_verified_at=utcnow(),
        last_authenticated_at=utcnow(),
        session_status="available",
    )


async def test_unfinished_draft_waits_and_duplicate_refresh_has_one_message(factory):
    row, _ = await allow(factory, complete=False)
    assert row.requirements == ["resume_completion"]
    assert not await events(factory)
    async with factory() as session, session.begin():
        session.add(
            DomainProjection(
                consumer="candidate.registration",
                aggregate="candidate:1",
                version=1,
                data={"resume": True},
            )
        )
        await session.flush()
        row = await refresh_gupy_enrollment(session, 1, source="candidate-api")
        revision = row.desired_revision
        row = await refresh_gupy_enrollment(session, 1, source="candidate-api")
        assert not row.requirements
        assert row.desired_revision == revision
    [event] = await events(factory)
    assert event.destination == ACCOUNT_REQUESTED
    assert event.payload["data"] == {"environment": "test", "generation": 1, "revision": revision}


async def test_reopen_fence_and_binding_isolation(factory):
    await allow(factory)
    store = GupyConnectionStore(factory, "test")
    lease = await store.acquire(1, operation="login", ttl_s=120)
    for wrong_mailbox in (2, 3):
        with pytest.raises(ProfileBlockedError, match="gupy_mailbox_binding_mismatch"):
            await store.update(lease, mailbox_id=wrong_mailbox)
    with pytest.raises(ProfileBusyError):
        await store.acquire(1, operation="login", ttl_s=120)
    rotated = await store.rotate(lease, ttl_s=120)
    assert (rotated.owner, rotated.profile_id, rotated.generation) == (
        lease.owner,
        lease.profile_id,
        lease.generation,
    )
    assert rotated.fence == lease.fence + 1
    with pytest.raises(ProfileLeaseLostError):
        await store.update(lease, mailbox_id=1)
    with pytest.raises(ProfileLeaseLostError):
        await GupyConnectionStore(factory, "other").assert_lease(rotated, require_available=False)
    await store.update(rotated, mailbox_id=1, credential_ciphertext="encrypted-for-test")
    assert await store.get_credential(rotated) == "encrypted-for-test"


async def test_sync_converges_to_latest_revision_and_reconnect_emits_ready(factory):
    await allow(factory)
    store = GupyConnectionStore(factory, "test")
    await validate(store)
    lease = await store.acquire(1, operation="sync", ttl_s=120)
    row = await store.assert_lease(lease)
    revision = row.desired_revision
    with pytest.raises(ProfileBlockedError, match="credential_scope"):
        await store.get_credential(lease)
    async with factory() as session, session.begin():
        row, _ = await save_gupy_enrollment(session, 1, fields={"city": "Osasco"})
        assert row.desired_revision == revision + 1
    await store.finish(lease, applied_revision=revision)
    async with factory() as session:
        assert not await connection_ready(session, 1)
    assert (await events(factory))[-1].destination == PROFILE_REQUESTED
    lease = await store.acquire(1, operation="sync", ttl_s=120)
    await store.finish(lease, applied_revision=revision + 1)
    async with factory() as session:
        assert await connection_ready(session, 1, lock=True)
    assert (await events(factory))[-1].destination == INTEGRATION_READY
    lease = await store.acquire(1, operation="apply", ttl_s=120)
    await store.mark_unavailable(lease, "session_expired")
    await store.mark_unavailable(lease, "session_expired")
    assert (
        len([event for event in await events(factory) if event.source == "ats-application-worker"])
        == 1
    )
    await store.release(lease)
    await validate(store)
    assert (await events(factory))[-1].destination == INTEGRATION_READY


async def test_revocation_fences_active_lease_and_erases_credential(factory):
    await allow(factory)
    store = GupyConnectionStore(factory, "test")
    lease = await store.acquire(1, operation="login", ttl_s=120)
    await store.update(lease, mailbox_id=1, credential_ciphertext="encrypted-for-test")
    async with factory() as session, session.begin():
        row, _ = await save_gupy_enrollment(session, 1, authorized=False)
        assert row.generation == lease.generation + 1
        assert row.authorized_at is None
        assert await session.get(GupyCredential, (1, "test")) is None
    with pytest.raises(ProfileLeaseLostError):
        await store.update(lease, status_reason="stale_write")
    with pytest.raises(ProfileBlockedError):
        await store.acquire(1, operation="login", ttl_s=120)


async def test_disability_requires_separate_sharing_and_preserves_declined(factory):
    await allow(factory)
    async with factory() as session, session.begin():
        snapshot = await gupy_profile_snapshot(session, 1)
        assert snapshot["disability_status"] is None and snapshot["disability_types"] is None
        await save_gupy_enrollment(session, 1, fields={"share_disability": True})
        snapshot = await gupy_profile_snapshot(session, 1)
        assert snapshot["disability_status"] == "Sim" and snapshot["disability_types"] == "Auditiva"
        data = await session.get(CandidateApplicationData, 1)
        data.disability_status, data.disability_types = "prefer_not_to_answer", None
        await session.flush()
        assert (await gupy_profile_snapshot(session, 1))[
            "disability_status"
        ] == "prefer_not_to_answer"


async def test_identity_mismatch_parks_ready_connection_without_reconnect(factory):
    await allow(factory)
    store = GupyConnectionStore(factory, "test")
    await validate(store)
    lease = await store.acquire(1, operation="sync", ttl_s=120)
    row = await store.assert_lease(lease)
    with pytest.raises(ProfileBlockedError, match="gupy_identity_review_scope"):
        await store.mark_identity_mismatch(lease)
    await store.finish(lease, applied_revision=row.desired_revision)
    lease = await store.acquire(1, operation="apply", ttl_s=120)
    previous = await events(factory)
    await store.mark_identity_mismatch(lease)
    await store.release(lease)
    row = await store.get(1)
    assert row.account_status == "link_required"
    assert row.session_status == "unavailable"
    assert len(await events(factory)) == len(previous)
    async with factory() as session:
        assert not await connection_ready(session, 1)
