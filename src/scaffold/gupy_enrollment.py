"""Canonical candidate data and transactional Gupy provisioning/synchronization intent."""

import hashlib
import json
import re
from datetime import UTC, date, datetime
from uuid import uuid4

from sqlalchemy import select

from scaffold.candidate_profile import normalize_cpf
from scaffold.gupy_connections import (
    ACCOUNT_REQUESTED,
    PROFILE_REQUESTED,
    account_available,
    gupy_environment,
    gupy_integration_enabled,
    publish_connection,
    utcnow,
)
from scaffold.models.candidate.candidate_application_data import CandidateApplicationData
from scaffold.models.candidate.candidates import Candidate
from scaffold.models.domain_delivery import DomainProjection
from scaffold.models.gupy_connection import GupyConnection, GupyCredential, GupyEnrollmentData
from scaffold.models.resume.resume_build_sessions import ResumeBuildSession
from scaffold.models.resume.resume_profile_education import ResumeProfileEducation
from scaffold.models.resume.resume_profile_experiences import ResumeProfileExperience
from scaffold.models.resume.resume_profile_languages import ResumeProfileLanguage
from scaffold.models.resume.resume_profiles import ResumeProfile

ENROLLMENT_FIELDS = {
    "country_of_origin",
    "birth_date",
    "city",
    "state",
    "postal_code",
    "street",
    "street_number",
    "address_complement",
    "share_disability",
}

_SECTIONS = {
    "experiences": (
        ResumeProfileExperience,
        ("empresa", "cargo", "atividades", "data_inicio", "data_saida", "is_current"),
    ),
    "education": (
        ResumeProfileEducation,
        ("nivel", "instituicao", "curso", "data_inicio", "data_termino", "is_current"),
    ),
    "languages": (ResumeProfileLanguage, ("idioma", "nivel")),
}


def _date_iso(value):
    return value.isoformat() if isinstance(value, date) else value


def _text(value):
    return value.strip() or None if isinstance(value, str) else None


async def gupy_profile_snapshot(session, candidate_id, environment=None):
    candidate = await session.get(Candidate, candidate_id)
    if candidate is None:
        raise ValueError("gupy_candidate_missing")
    fields = await session.scalar(
        select(CandidateApplicationData).where(
            CandidateApplicationData.candidate_id == candidate_id
        )
    )
    enrollment = await session.get(
        GupyEnrollmentData, (candidate_id, environment or gupy_environment())
    )
    resume = await session.scalar(
        select(ResumeProfile).where(ResumeProfile.candidate_id == candidate_id)
    )
    try:
        cpf = normalize_cpf(fields.cpf if fields else None)
    except ValueError:
        cpf = None
    snapshot = {field: _date_iso(getattr(enrollment, field, None)) for field in ENROLLMENT_FIELDS}
    snapshot.update(
        cpf=cpf,
        full_name=_text(candidate.full_name),
        phone=_text(candidate.phone),
        country=snapshot.pop("country_of_origin"),
        linkedin_url=_text(candidate.linkedin_url),
        resume_revision=resume.revision if resume else None,
        headline=_text(resume.headline) if resume else None,
        reviewed_sections=(resume.reviewed_sections or []) if resume else [],
        summary=_text(resume.summary) if resume else None,
        skills=(resume.skills or []) if resume else [],
    )
    for key, (model, names) in _SECTIONS.items():
        entries = (
            await session.scalars(
                select(model)
                .where(model.resume_profile_id == resume.id)
                .order_by(model.order_index, model.id)
            )
            if resume
            else ()
        )
        snapshot[key] = [
            {name: _date_iso(getattr(entry, name)) for name in names} for entry in entries
        ]
    for name in ("disability_status", "disability_types", "disability_cids"):
        snapshot[name] = (
            _text(getattr(fields, name, None)) if snapshot["share_disability"] else None
        )
    return snapshot


def _digest(row, snapshot):
    # Salt per connection, so matching inputs do not produce correlatable digests across candidates.
    raw = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(f"{row.profile_id}:{raw}".encode()).hexdigest()


async def _resume_complete(session, candidate_id, snapshot):
    if snapshot["resume_revision"] is None:
        return False
    if (
        snapshot["headline"]
        and snapshot["summary"]
        and all(
            snapshot[section] or section in snapshot["reviewed_sections"] for section in _SECTIONS
        )
    ):
        return True
    recorded = await session.get(
        DomainProjection, ("candidate.registration", f"candidate:{candidate_id}")
    )
    if recorded and (recorded.data or {}).get("resume"):
        return True
    completed = await session.scalar(
        select(ResumeBuildSession.id)
        .where(
            ResumeBuildSession.candidate_id == candidate_id,
            ResumeBuildSession.status == "completed",
            ResumeBuildSession.completed_at.is_not(None),
        )
        .limit(1)
    )
    return completed is not None


def _missing_inputs(snapshot):
    missing = [
        field
        for field in (
            "cpf",
            "full_name",
            "birth_date",
            "country",
            "phone",
            "city",
            "state",
            "postal_code",
            "street",
        )
        if not snapshot[field]
    ]
    if snapshot["country"] not in (None, "BR"):
        missing.append("supported_identity_document")
    if snapshot["phone"] and not re.fullmatch(
        r"\+?\d{10,15}", re.sub(r"[\s().-]", "", snapshot["phone"])
    ):
        missing.append("valid_phone")
    if snapshot["birth_date"]:
        today = datetime.now(UTC).date()
        birth = date.fromisoformat(snapshot["birth_date"])
        age = today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))
        if age < 14:
            missing.append("age_requirement")
    return missing


async def _refresh(session, row, *, source):
    snapshot = await gupy_profile_snapshot(session, row.candidate_id, row.environment)
    missing = _missing_inputs(snapshot)
    if not row.authorized_at:
        missing.append("authorization")
    if not await _resume_complete(session, row.candidate_id, snapshot):
        missing.append("resume_completion")
    identity = _digest(row, [snapshot["cpf"], snapshot["country"]])
    if (
        row.identity_fingerprint
        and row.identity_fingerprint != identity
        and (row.submission_started_at is not None or row.provider_account_id is not None)
    ):
        row.status_reason = "gupy_identity_change_requires_rebinding"
        row.session_status = "unavailable"
        missing.append("account_identity_review")
    else:
        row.identity_fingerprint = identity
    fingerprint = _digest(row, [snapshot, missing])
    if row.data_fingerprint != fingerprint:
        row.data_fingerprint = fingerprint
        row.desired_revision += 1
    row.requirements = missing
    row.provisioning_status = "required_data_missing" if missing else "ready"
    if missing or not gupy_integration_enabled():
        return
    if account_available(row) and row.applied_revision < row.desired_revision:
        await publish_connection(session, row, PROFILE_REQUESTED, source=source)
    elif row.session_status != "available" and row.account_status != "link_required":
        await publish_connection(session, row, ACCOUNT_REQUESTED, source=source)


async def refresh_gupy_enrollment(session, candidate_id, *, source, environment=None):
    """Call in the transaction that changed candidate/application/resume facts."""
    if not gupy_integration_enabled():
        return None
    await session.execute(
        select(Candidate.id).where(Candidate.id == candidate_id).with_for_update()
    )
    row = await session.get(
        GupyConnection, (candidate_id, environment or gupy_environment()), with_for_update=True
    )
    if row is not None:
        await _refresh(session, row, source=source)
    return row


async def save_gupy_enrollment(
    session, candidate_id, *, authorized=None, fields=None, environment=None
):
    environment = environment or gupy_environment()
    candidate = await session.scalar(
        select(Candidate.id).where(Candidate.id == candidate_id).with_for_update()
    )
    if candidate is None:
        raise LookupError("gupy_candidate_missing")
    key = (candidate_id, environment)
    row = await session.get(GupyConnection, key, with_for_update=True)
    if row is None:
        row = GupyConnection(
            candidate_id=candidate_id, environment=environment, profile_id=str(uuid4())
        )
        session.add(row)
        await session.flush()
    enrollment = await session.get(GupyEnrollmentData, key)
    if enrollment is None:
        enrollment = GupyEnrollmentData(candidate_id=candidate_id, environment=environment)
        session.add(enrollment)
    for field, value in (fields or {}).items():
        if field not in ENROLLMENT_FIELDS:
            raise ValueError("gupy_enrollment_field_invalid")
        setattr(enrollment, field, value)
    if authorized is True and row.authorized_at is None:
        row.authorized_at = utcnow()
    elif authorized is False and row.authorized_at is not None:
        row.authorized_at = None
        row.session_status = "unavailable"
        row.account_status = (
            "link_required" if (row.provider_account_id or row.submission_started_at) else "pending"
        )
        row.status_reason = "candidate_revoked_authorization"
        row.generation += 1
        row.fence += 1
        row.lease_owner = row.lease_operation = row.lease_expires_at = None
        credential = await session.get(GupyCredential, key)
        if credential is not None:
            await session.delete(credential)
    await session.flush()
    await _refresh(session, row, source="candidate-api")
    return row, enrollment
