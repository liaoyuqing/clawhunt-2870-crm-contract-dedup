"""AC4 -- the read-only report lists active pairs scoring >= 90 only."""
from __future__ import annotations

from datetime import date

from crm.dedup.contract import score_pair
from tests.conftest import COMPANY_B, make_contract


WINDOW = dict(status="active", start=date(2026, 1, 1), end=date(2026, 12, 31))


def pair_set(body):
    return {frozenset((p["a_id"], p["b_id"])) for p in body["pairs"]}


def test_report_lists_only_active_pairs_scored_at_least_90(db, client):
    low = make_contract(db, contract_no="HT-1000", amount_fen=1_000_000, esign_flow_id="ES-L", **WINDOW)
    high = make_contract(db, contract_no="HT-2000", amount_fen=1_000_000, esign_flow_id="ES-L", **WINDOW)
    eq_a = make_contract(db, contract_no="HT-3000", amount_fen=3_000_000, **WINDOW)
    eq_b = make_contract(db, contract_no="ht-3000", amount_fen=3_000_000, **WINDOW)
    near = make_contract(db, contract_no="HT-4000", amount_fen=1_500_000, **WINDOW)
    far = make_contract(db, contract_no="HT-5000", amount_fen=1_500_000, start=date(2027, 1, 1), end=date(2027, 12, 31), status="active")
    other_company = make_contract(
        db, contract_no="HT-6000", amount_fen=1_500_000, company_id=COMPANY_B, **WINDOW
    )
    # noise: same identity as the 100 pair but not active / soft-deleted
    make_contract(db, contract_no="HT-1000", amount_fen=1_000_000, esign_flow_id="ES-L", status="draft")
    retired = make_contract(
        db, contract_no="HT-2000", amount_fen=1_000_000, esign_flow_id="ES-L", **WINDOW
    )
    retired.deleted_at = retired.created_at
    db.commit()

    assert score_pair(low, high) == 100
    assert score_pair(eq_a, eq_b) == 95
    assert score_pair(near, far) == 0  # same amount, but the periods do not overlap
    assert score_pair(near, other_company) == 0

    response = client.get("/api/crm/contracts/duplicates/report")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 2
    assert len(body["pairs"]) == 2
    assert all(p["score"] >= 90 for p in body["pairs"])
    assert {p["score"] for p in body["pairs"]} == {100, 95}
    assert pair_set(body) == {
        frozenset((str(low.id), str(high.id))),
        frozenset((str(eq_a.id), str(eq_b.id))),
    }


def test_report_keeps_a_score_of_exactly_90_and_drops_70(db, client):
    eq_a = make_contract(db, contract_no="HT-7100", amount_fen=800_000, **WINDOW)
    eq_b = make_contract(db, contract_no="HT-7200", amount_fen=800_000, **WINDOW)
    near = make_contract(db, contract_no="HT-7300", amount_fen=804_000, **WINDOW)
    db.commit()
    assert score_pair(eq_a, eq_b) == 90
    assert score_pair(eq_a, near) == 70

    body = client.get("/api/crm/contracts/duplicates/report").json()

    assert body["total"] == 1
    assert body["pairs"][0]["score"] == 90
    assert body["pairs"][0]["reason"] == "amount_equal"


def test_report_pagination_keeps_total(db, client):
    for index in range(3):
        make_contract(db, contract_no=f"HT-8{index}00", amount_fen=500_000 + index * 1_000, **WINDOW)
        make_contract(db, contract_no=f"HT-9{index}00", amount_fen=500_000 + index * 1_000, **WINDOW)
    db.commit()

    first = client.get(
        "/api/crm/contracts/duplicates/report", params={"limit": 1, "offset": 0}
    ).json()
    second = client.get(
        "/api/crm/contracts/duplicates/report", params={"limit": 1, "offset": 1}
    ).json()

    assert first["total"] == second["total"] == 3
    assert len(first["pairs"]) == len(second["pairs"]) == 1
    assert first["pairs"][0] != second["pairs"][0]