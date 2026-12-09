"""Routes for duplicate detection, draft merge and the read-only report.

    POST /api/crm/contracts/duplicate-check
    GET  /api/crm/contracts/{id}/duplicates
    POST /api/crm/contracts/merge              (permission crm.contract.merge)
    GET  /api/crm/contracts/duplicates/report

Declared before the {contract_id} route so the literal path wins.
"""
from __future__ import annotations

import uuid as uuid_mod
from datetime import datetime, timezone

from contextlib import contextmanager

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from crm import iam
from crm.dedup import service
from crm.dedup.contract import DuplicateHit, matched_rules, score_payload_against
from crm.models import Contract
from crm.schemas import (
    DuplicateCheckIn,
    DuplicateCheckOut,
    DuplicateOut,
    MergeIn,
    MergeOut,
    ReportOut,
)

router = APIRouter(prefix="/api/crm/contracts", tags=["crm-contracts"])


def get_db(request: Request):
    """One session per request; the factory lives on app.state."""
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def session_transaction(session: Session, *, outer: bool = False):
    """Run the block in ONE transaction and return a mark() to commit it.

    With outer=False the session joins the caller's transaction when there is
    one (a test fixture keeps one open and rolls everything back at teardown)
    and opens its own otherwise; nothing is committed, the caller decides.
    With outer=True the block owns the transaction boundary and mark()
    commits exactly once. mark() is idempotent either way.
    """
    state = {"done": False}

    def mark():
        if outer and not state["done"]:
            state["done"] = True
            session.commit()

    if outer and not session.in_transaction():
        session.begin()
    yield mark


def _error(status: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    body = {"code": code, "message": message}
    if details:
        body["details"] = details
    return JSONResponse(status_code=status, content=body)


def _to_out(row: Contract, score: int, reason: str) -> DuplicateOut:
    return DuplicateOut(
        contract_id=row.id,
        score=score,
        reason=reason,
        contract_no=row.contract_no,
        amount_fen=int(row.amount_fen),
        status=row.status,
        esign_status=row.esign_status,
        start_date=row.start_date,
        end_date=row.end_date,
    )


@router.post("/duplicate-check", response_model=DuplicateCheckOut)
def duplicate_check(payload: DuplicateCheckIn, db: Session = Depends(get_db)):
    """Pre-create hint: score a not-yet-saved contract against live contracts."""
    with session_transaction(db) as mark:
        rows = list(db.scalars(select(Contract).where(Contract.deleted_at.is_(None))))
        mark()
    hits: list[DuplicateHit] = []
    for row in rows:
        hit = score_payload_against(payload, row)
        if hit is not None:
            hits.append(hit)
    hits.sort(key=lambda h: (-h.score, str(h.contract_id)))
    by_id = {row.id: row for row in rows}
    out = [_to_out(by_id[h.contract_id], h.score, h.reason) for h in hits]
    return DuplicateCheckOut(duplicates=out, max_score=max((h.score for h in hits), default=0))


@router.post("/merge", response_model=MergeOut)
def merge(
    payload: MergeIn,
    db: Session = Depends(get_db),
    principal: iam.Principal = Depends(iam.get_principal),
):
    try:
        principal.require(iam.MERGE_PERMISSION)
    except iam.IamError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    try:
        with session_transaction(db, outer=True) as mark:
            result = service.merge_contracts(
                db,
                payload.master_id,
                payload.duplicate_ids,
                payload.confirm,
                actor_id=principal.user_id,
            )
            mark()
    except iam.IamError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    except service.MergeError as exc:
        return _error(exc.status_code, exc.code, exc.message, exc.details)
    return MergeOut(
        master_id=result.master_id,
        merged_ids=result.merged_ids,
        memberships_moved=result.memberships_moved,
        receivables_moved=result.receivables_moved,
        receivables_retired=result.receivables_retired,
        change_event=result.change_event,
    )


@router.get("/duplicates/report", response_model=ReportOut)
def duplicates_report(
    db: Session = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """Read-only: active contract pairs scoring >= 90, for manual review."""
    with session_transaction(db) as mark:
        report = service.build_report(db, limit=limit, offset=offset)
        mark()
    report["generated_at"] = datetime.now(timezone.utc)
    return ReportOut(**report)


@router.get("/{contract_id}/duplicates", response_model=list[DuplicateOut])
def list_duplicates(contract_id: uuid_mod.UUID, db: Session = Depends(get_db)):
    try:
        target = service._load_contract(db, contract_id)
    except service.MergeError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    with session_transaction(db) as mark:
        rows = list(
            db.scalars(
                select(Contract).where(Contract.deleted_at.is_(None), Contract.id != contract_id)
            )
        )
        mark()
    out = []
    for row in rows:
        reasons = matched_rules(target, row)
        if not reasons:
            continue
        score = max(service.SCORE_BY_REASON[r] for r in reasons)
        out.append(_to_out(row, score, reasons[0]))
    out.sort(key=lambda d: (-d.score, str(d.contract_id)))
    return out