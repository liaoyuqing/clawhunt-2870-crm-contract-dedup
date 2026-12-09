"""AC2 and AC3 -- merge guard rails and receivable-period handling.

Every test calls the API through TestClient and then reads the database back,
so the assertions are about persisted rows and not only response bodies.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from crm import iam
from crm.models import Contract, Membership, Receivable
from tests.conftest import add_membership, add_periods, make_contract


def snapshot(db, model):
    rows = db.scalars(select(model).order_by(model.id)).all()
    return [{c.name: getattr(row, c.name) for c in model.__table__.columns} for row in rows]


def all_tables(db):
    return {m.__tablename__: snapshot(db, m) for m in (Contract, Membership, Receivable)}


def merge(client, master, duplicates, confirm=True):
    return client.post(
        "/api/crm/contracts/merge",
        json={
            "master_id": str(master.id),
            "duplicate_ids": [str(d.id) for d in duplicates],
            "confirm": confirm,
        },
    )


@pytest.mark.parametrize("esign_status", ["signed", "completed"])
def test_signed_or_completed_duplicate_returns_409_and_changes_nothing(
    db, client, esign_status
):
    master = make_contract(db, contract_no="HT-2026-001", amount_fen=1_200_000)
    signed = make_contract(
        db, contract_no="HT-2026-001-OLD", amount_fen=1_200_000, esign_status=esign_status
    )
    add_membership(db, signed)
    add_periods(db, signed, [400_000, 400_000, 400_000])
    db.commit()
    before = all_tables(db)

    response = merge(client, master, [signed])

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "CRM_MERGE_CONTRACT_SIGNED"
    assert body["details"]["contract_id"] == str(signed.id)
    assert body["details"]["esign_status"] == esign_status
    assert all_tables(db) == before, "a rejected merge must not touch any row"
    assert db.get(Contract, signed.id).merged_into_id is None
    assert db.get(Contract, signed.id).deleted_at is None
    assert db.get(Contract, master.id).updated_at == before["contracts"][0]["updated_at"]


@pytest.mark.parametrize("esign_status", ["not_started", "rejected", "expired", "revoked"])
def test_allowed_esign_statuses_can_merge(db, client, esign_status):
    master = make_contract(db, contract_no="HT-2026-100", amount_fen=1_200_000)
    dup = make_contract(
        db, contract_no="HT-2026-101", amount_fen=1_200_000, esign_status=esign_status
    )
    db.commit()

    response = merge(client, master, [dup])

    assert response.status_code == 200, response.text
    assert response.json()["merged_ids"] == [str(dup.id)]


def test_second_duplicate_signed_blocks_the_whole_merge(db, client):
    """Every id is validated before the first write (no partial merge)."""
    master = make_contract(db, contract_no="HT-A", amount_fen=1_000_000)
    first = make_contract(db, contract_no="HT-A-1", amount_fen=1_000_000)
    second = make_contract(
        db, contract_no="HT-A-2", amount_fen=1_000_000, esign_status="signed"
    )
    add_periods(db, first, [1_000_000])
    add_membership(db, first)
    db.commit()
    before = all_tables(db)

    response = merge(client, master, [first, second])

    assert response.status_code == 409
    assert snapshot(db, Contract) == before["contracts"]
    assert snapshot(db, Receivable) == before["receivables"]


def test_merge_requires_permission_code(db, client):
    master = make_contract(db, contract_no="HT-B", amount_fen=500_000)
    dup = make_contract(db, contract_no="HT-B-1", amount_fen=500_000)
    add_periods(db, dup, [500_000])
    db.commit()
    before = all_tables(db)
    client.app.dependency_overrides[iam.get_principal] = lambda: iam.Principal(
        user_id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        site_id=uuid.uuid4(),
        permissions=frozenset(),
    )

    response = merge(client, master, [dup])

    assert response.status_code == 403
    assert response.json()["code"] == "CRM_PERMISSION_DENIED"
    assert all_tables(db) == before


def test_master_without_periods_receives_all_periods(db, client):
    """AC3: master has no periods -> the duplicate's 3 periods move over intact."""
    master = make_contract(db, contract_no="HT-2026-200", amount_fen=1_200_000)
    dup = make_contract(db, contract_no="HT-2026-200B", amount_fen=1_200_000)
    periods = add_periods(db, dup, [400_000, 400_000, 400_000])
    member = add_membership(db, dup)
    db.commit()
    expected = [(p.seq, p.amount_fen, p.due_date) for p in periods]

    response = merge(client, master, [dup])

    assert response.status_code == 200, response.text
    assert response.json()["receivables_moved"] == 3
    rows = db.scalars(
        select(Receivable)
        .where(Receivable.contract_id == master.id, Receivable.deleted_at.is_(None))
        .order_by(Receivable.seq)
    ).all()
    assert len(rows) == 3
    assert [(r.seq, r.amount_fen, r.due_date) for r in rows] == expected
    assert sum(r.amount_fen for r in rows) == 1_200_000
    assert {r.retired_by_merge for r in rows} == {False}
    assert db.get(Membership, member.id).contract_id == master.id
    merged = db.get(Contract, dup.id)
    assert merged.merged_into_id == master.id
    assert merged.deleted_at is not None


def test_two_duplicates_both_move_their_periods(db, client):
    master = make_contract(db, contract_no="HT-2026-250", amount_fen=1_200_000)
    one = make_contract(db, contract_no="HT-2026-250A", amount_fen=1_200_000)
    two = make_contract(db, contract_no="HT-2026-250B", amount_fen=1_200_000)
    add_periods(db, one, [600_000, 600_000])
    add_periods(db, two, [1_200_000])
    db.commit()

    body = merge(client, master, [one, two]).json()

    assert body["receivables_moved"] == 3
    rows = db.scalars(
        select(Receivable).where(Receivable.contract_id == master.id, Receivable.deleted_at.is_(None))
    ).all()
    assert len(rows) == 3
    assert sum(r.amount_fen for r in rows) == 2_400_000


def test_master_with_periods_retires_duplicate_periods(db, client):
    master = make_contract(db, contract_no="HT-2026-300", amount_fen=1_200_000)
    master_periods = add_periods(db, master, [600_000, 600_000])
    dup = make_contract(db, contract_no="HT-2026-300B", amount_fen=1_200_000)
    dup_periods = add_periods(db, dup, [400_000, 400_000, 400_000])
    db.commit()

    response = merge(client, master, [dup])

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["receivables_moved"], body["receivables_retired"]) == (0, 3)
    live = db.scalars(
        select(Receivable).where(
            Receivable.contract_id == master.id, Receivable.deleted_at.is_(None)
        )
    ).all()
    assert [r.id for r in live] == [p.id for p in master_periods]
    for period in dup_periods:
        row = db.get(Receivable, period.id)
        assert row.deleted_at is not None, "periods are soft-deleted, never hard-deleted"
        assert row.retired_by_merge is True
        assert row.contract_id == dup.id
    assert db.get(Contract, dup.id).merged_into_id == master.id


def test_period_with_money_received_blocks_merge(db, client):
    master = make_contract(db, contract_no="HT-2026-400", amount_fen=900_000)
    dup = make_contract(db, contract_no="HT-2026-400B", amount_fen=900_000)
    add_periods(db, dup, [300_000, 300_000, 300_000], received={2: 150_000})
    db.commit()
    before = all_tables(db)

    response = merge(client, master, [dup])

    assert response.status_code == 409
    assert response.json()["code"] == "CRM_MERGE_RECEIVABLE_PAID"
    assert all_tables(db) == before


def test_merge_records_change_event(db, client):
    master = make_contract(db, contract_no="HT-2026-500", amount_fen=100_000)
    dup = make_contract(db, contract_no="HT-2026-500B", amount_fen=100_000)
    add_membership(db, dup)
    db.commit()

    response = merge(client, master, [dup])

    assert response.status_code == 200
    event = response.json()["change_event"]
    assert event["action"] == "merge"
    assert event["entity"] == "contract"
    assert event["entity_id"] == str(master.id)
    assert event["payload"]["merged_ids"] == [str(dup.id)]
    assert event["stub"] is True
    assert response.json()["memberships_moved"] == 1


def test_invalid_duplicate_count_is_rejected(db, client):
    master = make_contract(db, contract_no="HT-2026-600", amount_fen=100_000)
    dup = make_contract(db, contract_no="HT-2026-600B", amount_fen=100_000)
    db.commit()
    response = client.post(
        "/api/crm/contracts/merge",
        json={
            "master_id": str(master.id),
            "duplicate_ids": [str(uuid.uuid4()) for _ in range(4)],
            "confirm": True,
        },
    )
    assert response.status_code == 422
    assert db.get(Contract, dup.id).merged_into_id is None


def test_confirm_false_is_rejected_without_writes(db, client):
    master = make_contract(db, contract_no="HT-2026-650", amount_fen=100_000)
    dup = make_contract(db, contract_no="HT-2026-651", amount_fen=100_000)
    db.commit()
    response = merge(client, master, [dup], confirm=False)
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_MERGE_CONFIRM_REQUIRED"
    assert db.get(Contract, dup.id).merged_into_id is None