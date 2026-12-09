"""Pydantic request/response models for the de-duplication API."""
from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DuplicateCheckIn(BaseModel):
    company_id: uuid.UUID
    contract_no: str = Field(min_length=1, max_length=64)
    amount_fen: int = Field(ge=0)
    start_date: date
    end_date: date
    esign_flow_id: str | None = Field(default=None, max_length=64)

    @field_validator("end_date")
    @classmethod
    def _period_order(cls, v: date, info):
        start = info.data.get("start_date")
        if start is not None and v < start:
            raise ValueError("end_date must not precede start_date")
        return v


class DuplicateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    contract_id: uuid.UUID
    score: int
    reason: str
    contract_no: str | None = None
    amount_fen: int | None = None
    status: str | None = None
    esign_status: str | None = None
    start_date: date | None = None
    end_date: date | None = None


class DuplicateCheckOut(BaseModel):
    duplicates: list[DuplicateOut]
    max_score: int


class MergeIn(BaseModel):
    master_id: uuid.UUID
    duplicate_ids: list[uuid.UUID] = Field(min_length=1, max_length=3)
    confirm: bool


class MergeOut(BaseModel):
    master_id: uuid.UUID
    merged_ids: list[uuid.UUID]
    memberships_moved: int
    receivables_moved: int
    receivables_retired: int
    change_event: dict


class ReportPair(BaseModel):
    a_id: str
    b_id: str
    a_contract_no: str | None
    b_contract_no: str | None
    amount_fen_a: int
    amount_fen_b: int
    score: int
    reason: str


class ReportOut(BaseModel):
    total: int
    limit: int
    offset: int
    generated_at: datetime
    pairs: list[ReportPair]
