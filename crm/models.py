"""SQLAlchemy 2 models for the contract de-duplication work order.

Every business table carries id (UUID), org_id, site_id, created_at, created_by,
updated_at and deleted_at; money is stored as integer fen ('amount_fen').
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    func,
)
from sqlalchemy import event, false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class AuditMixin:
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Contract(AuditMixin, Base):
    """A membership contract (draft / active / archived) owned by a company."""

    __tablename__ = "contracts"

    company_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    contract_no: Mapped[str] = mapped_column(String(64))
    # denormalised key used by rule R2; maintained by event listeners below
    contract_no_norm: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    esign_flow_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    amount_fen: Mapped[int] = mapped_column(Integer)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    # server_default so the status is a stored value the moment the row is
    # inserted (python-side defaults are not echoed back on PostgreSQL).
    status: Mapped[str] = mapped_column(String(16), server_default="draft", default="draft")
    esign_status: Mapped[str] = mapped_column(
        String(16), server_default="not_started", default="not_started"
    )
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("contracts.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        CheckConstraint("status in ('draft','active','archived')", name="ck_contracts_status"),
        CheckConstraint("amount_fen >= 0", name="ck_contracts_amount"),
        Index("ix_contracts_company_active", "company_id", "status"),
    )


class Membership(AuditMixin, Base):
    """Membership row; its contract_id is the only link to a contract."""

    __tablename__ = "memberships"

    company_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    contract_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)


class Receivable(AuditMixin, Base):
    """One scheduled payment period ('receivable plan' / 回款期次)."""

    __tablename__ = "receivables"

    contract_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    amount_fen: Mapped[int] = mapped_column(Integer)
    due_date: Mapped[date] = mapped_column(Date)
    # money actually collected for this period; > 0 blocks a merge
    received_fen: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    # periods retired because their contract was merged into another one
    retired_by_merge: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)

    __table_args__ = (
        CheckConstraint("amount_fen >= 0", name="ck_receivables_amount"),
        CheckConstraint("received_fen >= 0", name="ck_receivables_received"),
        Index("ix_receivables_contract", "contract_id"),
    )


# --- contract_no normalisation (rule R2) -------------------------------------
def normalize_contract_no(value: str | None) -> str | None:
    """Upper-case and strip hyphens; all-hyphen input collapses to None."""
    if not value:
        return None
    norm = value.replace("-", "").strip().upper()
    return norm or None


@event.listens_for(Contract.contract_no, "set", retval=True)
def _sync_contract_no_norm(target: Contract, value, oldvalue, initiator):
    target.contract_no_norm = normalize_contract_no(value)
    return value
