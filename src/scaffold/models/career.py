"""Incremental career reports, isolated by candidate."""

from datetime import date

from sqlalchemy import BigInteger, Date, ForeignKey, Index, Integer, JSON, LargeBinary, String
from sqlalchemy.dialects.mysql import LONGBLOB
from sqlalchemy.orm import Mapped, mapped_column

from scaffold.base import CoreBase


class Owned:
    candidate_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("candidates.id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
        sort_order=-10,
    )


class Pair(Owned):
    target_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)


class CareerPending(Pair, CoreBase):
    __tablename__ = "career_pending"
    token: Mapped[str] = mapped_column(String(32))


class CareerState(Owned, CoreBase):
    __tablename__ = "career_processing_state"
    progress: Mapped[dict] = mapped_column(JSON)
    published: Mapped[date | None] = mapped_column(Date)
    report: Mapped[dict | None] = mapped_column(JSON)


class CareerInsight(Pair, CoreBase):
    __tablename__ = "career_job_insights"
    __table_args__ = (Index("ix_career_bucket", "candidate_id", "target_id", "bucket", "day"),)
    bucket: Mapped[int] = mapped_column(Integer)
    day: Mapped[date] = mapped_column(Date)
    payload: Mapped[dict] = mapped_column(JSON)


class CareerReport(Owned, CoreBase):
    __tablename__ = "career_reports"
    target_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    bucket: Mapped[int] = mapped_column(Integer, primary_key=True)
    expires: Mapped[date] = mapped_column(Date)
    metrics: Mapped[dict] = mapped_column(JSON)
    payload: Mapped[bytes] = mapped_column(LargeBinary().with_variant(LONGBLOB(), "mysql"))


class CareerMetrics(Owned, CoreBase):
    __tablename__ = "career_daily_metrics"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    totals: Mapped[dict] = mapped_column(JSON)
