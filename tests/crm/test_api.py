"""The two read APIs: duplicate-check before creation and {id}/duplicates."""
from __future__ import annotations

from datetime import date

from tests.conftest import make_contract


def test_duplicate_check_scores_a_draft_payload(db, client):
    stored = make_contract(db, contract_no="HT-2026-700", amount_fen=1_000_000)
    db.commit()

    response = client.post(
        "/api/crm/contracts/duplicate-check",
        json={
            "company_id": str(stored.company_id),
            "contract_no": "ht2026700",
            "amount_fen": 1_000_000,
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["max_score"] == 95
    assert [d["contract_id"] for d in body["duplicates"]] == [str(stored.id)]
    assert body["duplicates"][0]["reason"] == "contract_no"


def test_duplicate_check_returns_empty_list_when_nothing_matches(db, client):
    make_contract(db, contract_no="HT-2026-800", amount_fen=1_000_000)
    db.commit()
    response = client.post(
        "/api/crm/contracts/duplicate-check",
        json={
            "company_id": "44444444-4444-4444-8444-444444444444",
            "contract_no": "HT-ZZZ",
            "amount_fen": 9_999_999,
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
        },
    )
    assert response.status_code == 200
    assert response.json() == {"duplicates": [], "max_score": 0}


def test_duplicate_check_rejects_inverted_period(db, client):
    response = client.post(
        "/api/crm/contracts/duplicate-check",
        json={
            "company_id": "33333333-3333-4333-8333-333333333333",
            "contract_no": "HT-X",
            "amount_fen": 1,
            "start_date": "2026-12-31",
            "end_date": "2026-01-01",
        },
    )
    assert response.status_code == 422


def test_contract_duplicates_lists_hits_and_ignores_self(db, client):
    target = make_contract(db, contract_no="HT-2026-900", amount_fen=1_000_000, status="active")
    same_no = make_contract(db, contract_no="ht2026900", amount_fen=1_500_000, status="active")
    same_amount = make_contract(db, contract_no="HT-2026-901", amount_fen=1_000_000)
    make_contract(db, contract_no="HT-OTHER", amount_fen=9_000_000, status="active")
    db.commit()

    response = client.get(f"/api/crm/contracts/{target.id}/duplicates")

    assert response.status_code == 200, response.text
    body = response.json()
    assert [(d["contract_id"], d["score"]) for d in body] == [
        (str(same_no.id), 95),
        (str(same_amount.id), 90),
    ]


def test_contract_duplicates_404_for_unknown_id(db, client):
    response = client.get("/api/crm/contracts/00000000-0000-4000-8000-000000000000/duplicates")
    assert response.status_code == 404
    assert response.json()["code"] == "CRM_MERGE_NOT_FOUND"