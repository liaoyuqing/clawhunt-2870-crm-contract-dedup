"""Merge service and duplicate report for CRM contracts.

Merge rules (all validated before the first write, then executed in ONE
transaction):
  * 1-3 duplicate ids, all distinct and different from master_id;
  * every record must be status=draft and its esign_status in
    MERGEABLE_ESIGN_STATUSES, otherwise 409 CRM_MERGE_CONTRACT_SIGNED;
  * a receivable period that already collected money (received_fen > 0) on a
    duplicate blocks the merge with 409 CRM_MERGE_RECEIVABLE_PAID;
  * memberships of the duplicates are re-pointed to the master;
  * if the master has no periods yet, the duplicates' periods move over
    (contract_id, seq, amount_fen and due_date preserved);
  * otherwise the duplicates' periods are soft-deleted (retired_by_merge);
  * duplicates get merged_into_id + deleted_at (soft delete);
  * record_change(action=merge) is called once at the end.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from crm.dedup.contract import (
    REASON_BY_SCORE,
    SCORE_BY_REASON,
    DuplicateHit,
    all_pairs,
    matched_rules,
    pair_key,
)
from crm.models import Contract, Membership, Receivable
from crm.stubs import record_change

MERGEABLE_ESIGN_STATUSES = frozenset({"not_started", "rejected", "expired", "revoked"})
MAX_DUPLICATES = 3
REPORT_MIN_SCORE = 90


class MergeError(Exception):
    """Raised before any write happens; carries the API error code."""

    def __init__(self, code: str, message: str, status_code: int = 409, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


@dataclass
class MergeResult:
    master_id: uuid.UUID
    merged_ids: list[uuid.UUID]
    memberships_moved: int
    receivables_moved: int
    receivables_retired: int
    change_event: dict = field(default_factory=dict)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _require_uuid(value, name: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise MergeError("CRM_MERGE_INVALID_REQUEST", f"{name} is not a UUID", 422) from exc


def _load_contract(session: Session, contract_id: uuid.UUID) -> Contract:
    row = session.get(Contract, contract_id)
    if row is None or row.deleted_at is not None:
        raise MergeError("CRM_MERGE_NOT_FOUND", f"contract {contract_id} not found", 404)
    return row


def _validate_mergeable(rows: Sequence[Contract]) -> None:
    for row in rows:
        if row.status != "draft" or row.esign_status not in MERGEABLE_ESIGN_STATUSES:
            raise MergeError(
                "CRM_MERGE_CONTRACT_SIGNED",
                "only draft contracts that are unsigned (not_started / rejected / "
                "expired / revoked) may be merged",
                details={
                    "contract_id": str(row.id),
                    "status": row.status,
                    "esign_status": row.esign_status,
                },
            )


def _periods(session: Session, contract_id: uuid.UUID) -> list[Receivable]:
    stmt = (
        select(Receivable)
        .where(Receivable.contract_id == contract_id, Receivable.deleted_at.is_(None))
        .order_by(Receivable.seq)
    )
    return list(session.scalars(stmt))


def merge_contracts(
    session: Session,
    master_id,
    duplicate_ids: Iterable,
    confirm: bool,
    actor_id=None,
) -> MergeResult:
    master_uuid = _require_uuid(master_id, "master_id")
    dup_ids = [_require_uuid(x, "duplicate_ids") for x in duplicate_ids]
    if confirm is not True:
        raise MergeError("CRM_MERGE_CONFIRM_REQUIRED", "confirm must be true", 422)
    if not 1 <= len(dup_ids) <= MAX_DUPLICATES:
        raise MergeError("CRM_MERGE_INVALID_REQUEST", "duplicate_ids must hold 1-3 ids", 422)
    if len(set(dup_ids)) != len(dup_ids):
        raise MergeError("CRM_MERGE_INVALID_REQUEST", "duplicate_ids contains repeats", 422)
    if master_uuid in dup_ids:
        raise MergeError("CRM_MERGE_INVALID_REQUEST", "master_id cannot also be a duplicate", 422)

    # ---- validation phase: read-only, nothing is flushed -----------------
    # A merge that fails validation must leave the session exactly as it
    # found it (no BEGIN echoed to the driver), so the driver only starts a
    # transaction once validation has passed.
    with session.no_autoflush:
        master = _load_contract(session, master_uuid)
        duplicates = [_load_contract(session, d) for d in dup_ids]
        _validate_mergeable([master, *duplicates])

        master_periods = _periods(session, master_uuid)
        duplicate_periods = [p for d in duplicates for p in _periods(session, d.id)]
    paid = [p for p in duplicate_periods if p.received_fen > 0]
    if paid:
        raise MergeError(
            "CRM_MERGE_RECEIVABLE_PAID",
            "a receivable period of a duplicate already received money",
            details={"receivable_ids": [str(p.id) for p in paid]},
        )

    # ---- write phase: one transaction, opened only after validation ------
    moved, retired, memberships_moved, event = _apply_merge(
        session, master_uuid, duplicates, master_periods, actor_id
    )
    return MergeResult(
        master_id=master_uuid,
        merged_ids=[d.id for d in duplicates],
        memberships_moved=memberships_moved,
        receivables_moved=moved,
        receivables_retired=retired,
        change_event=event,
    )


def _apply_merge(session, master_uuid, duplicates, master_periods, actor_id=None) -> tuple[int, int, int]:
    moved = retired = 0
    move_periods = not master_periods
    for duplicate in duplicates:
        session.execute(
            Membership.__table__.update()
            .where(Membership.contract_id == duplicate.id)
            .values(contract_id=master_uuid)
        )
        for period in _periods(session, duplicate.id):
            if move_periods:
                period.contract_id = master_uuid
                moved += 1
            else:
                period.deleted_at = utcnow()
                period.retired_by_merge = True
                retired += 1
        duplicate.merged_into_id = master_uuid
        duplicate.deleted_at = utcnow()

    memberships_moved = session.scalar(
        select(func.count()).select_from(Membership).where(Membership.contract_id == master_uuid)
    ) or 0

    event = record_change(
        session=session,
        entity="contract",
        action="merge",
        entity_id=master_uuid,
        actor_id=actor_id,
        payload={
            "master_id": str(master_uuid),
            "merged_ids": [str(d.id) for d in duplicates],
            "memberships_moved": int(memberships_moved),
            "receivables_moved": moved,
            "receivables_retired": retired,
        },
    )
    session.flush()
    return moved, retired, int(memberships_moved), event


def contract_duplicates(session: Session, contract_id, include_master: bool = False) -> list[DuplicateHit]:
    """GET /contracts/{id}/duplicates -- live contracts scoring > 0 against it."""
    target_id = _require_uuid(contract_id, "contract_id")
    target = _load_contract(session, target_id)
    rows = list(
        session.scalars(
            select(Contract).where(Contract.deleted_at.is_(None), Contract.id != target_id)
        )
    )
    hits: list[DuplicateHit] = []
    for row in rows:
        reasons = matched_rules(target, row)
        if not reasons:
            continue
        hits.append(DuplicateHit(row.id, max(SCORE_BY_REASON[r] for r in reasons), reasons[0]))
    hits.sort(key=lambda h: (-h.score, str(h.contract_id)))
    return hits


def active_filter(stmt):
    return stmt.where(Contract.status == "active", Contract.deleted_at.is_(None))


def build_report(session: Session, limit: int = 50, offset: int = 0) -> dict:
    """GET /contracts/duplicates/report.

    Only pairs where both contracts are status=active and not soft-deleted are
    scored, pairs must score >= 90, and each unordered pair appears once.
    """
    rows = list(session.scalars(active_filter(select(Contract)).order_by(Contract.created_at, Contract.id)))
    pairs = []
    seen: set[tuple[str, str]] = set()
    for left, right in all_pairs(rows):
        reasons = matched_rules(left, right)
        if not reasons:
            continue
        score = max(SCORE_BY_REASON[r] for r in reasons)
        if score < REPORT_MIN_SCORE:
            continue
        key = pair_key(left.id, right.id)
        if key in seen:
            continue
        seen.add(key)
        pairs.append({
            "a_id": str(key[0]),
            "b_id": str(key[1]),
            "score": score,
            "reason": REASON_BY_SCORE[score],
            "a_contract_no": left.contract_no if str(left.id) == key[0] else right.contract_no,
            "b_contract_no": right.contract_no if str(left.id) == key[0] else left.contract_no,
            "amount_fen_a": int(left.amount_fen if str(left.id) == key[0] else right.amount_fen),
            "amount_fen_b": int(right.amount_fen if str(left.id) == key[0] else left.amount_fen),
        })
    pairs.sort(key=lambda p: (-p["score"], p["a_id"], p["b_id"]))
    total = len(pairs)
    window = pairs[offset : offset + limit]
    return {"total": total, "limit": limit, "offset": offset, "pairs": window}