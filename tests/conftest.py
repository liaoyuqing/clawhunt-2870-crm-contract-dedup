"""Shared fixtures.

The tests need a real PostgreSQL 16 database (pgvector image is fine). The
DSN is read from DSH_CRM_TEST_DATABASE_URL only; the session user there must
be allowed to create schemas. Each test runs inside its own schema with an
outer transaction that is rolled back, so tables leave no residue.
"""
from __future__ import annotations

import os
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from crm import iam
from crm.main import create_app
from crm.models import Base, Contract, Membership, Receivable

TEST_URL_ENV = "DSH_CRM_TEST_DATABASE_URL"


@pytest.fixture(scope="session")
def engine():
    url = os.environ.get(TEST_URL_ENV)
    if not url:
        pytest.skip(f"{TEST_URL_ENV} is not set (PostgreSQL 16 required)")
    eng = create_engine(url, future=True)
    with eng.connect() as conn:
        version = conn.execute(text("show server_version")).scalar()
    if not str(version).startswith("16"):
        pytest.fail(f"server_version is {version}, the work order requires PostgreSQL 16")
    yield eng
    eng.dispose()


@pytest.fixture()
def db(engine):
    """One schema per test, one outer transaction, everything rolled back."""
    schema = "t_" + uuid.uuid4().hex[:12]
    with engine.connect() as conn:
        conn.execute(text(f'create schema "{schema}"'))
        conn.commit()
    try:
        with engine.connect() as conn:
            conn.execute(text(f'set search_path to "{schema}", public'))
            Base.metadata.create_all(conn)
            conn.commit()
        conn = engine.connect()
        # Force autobegin first (the SET above), then take that root transaction.
        conn.execute(text(f'set search_path to "{schema}", public'))
        trans = conn.get_transaction() or conn.begin()
        session = Session(bind=conn, future=True, expire_on_commit=False)
        try:
            yield session
        finally:
            session.close()
            if trans.is_active:
                trans.rollback()
            conn.close()
    finally:
        with engine.connect() as conn:
            conn.execute(text(f'drop schema "{schema}" cascade'))
            conn.commit()


@pytest.fixture()
def leftover_tables(engine):
    """Counts business tables left in public after the suite ran."""
    with engine.connect() as conn:
        return conn.execute(
            text(
                "select count(*) from information_schema.tables where table_schema = 'public' "
                "and table_name in ('contracts','memberships','receivables')"
            )
        ).scalar()

ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE = uuid.UUID("22222222-2222-4222-8222-222222222222")
COMPANY_A = uuid.UUID("33333333-3333-4333-8333-333333333333")
COMPANY_B = uuid.UUID("44444444-4444-4444-8444-444444444444")


def make_contract(
    db,
    *,
    company_id=COMPANY_A,
    contract_no="HT-2026-001",
    amount_fen=1_200_000,
    start=date(2026, 1, 1),
    end=date(2026, 12, 31),
    esign_flow_id=None,
    status="draft",
    esign_status="not_started",
):
    row = Contract(
        org_id=ORG,
        site_id=SITE,
        company_id=company_id,
        contract_no=contract_no,
        amount_fen=amount_fen,
        start_date=start,
        end_date=end,
        esign_flow_id=esign_flow_id,
        status=status,
        esign_status=esign_status,
    )
    db.add(row)
    db.flush()
    return row


def add_periods(db, contract, amounts, received=None, start_date=date(2026, 1, 1)):
    received = received or {}
    rows = []
    for index, amount in enumerate(amounts, start=1):
        row = Receivable(
            org_id=ORG,
            site_id=SITE,
            contract_id=contract.id,
            seq=index,
            amount_fen=amount,
            due_date=date(start_date.year, index, 10),
            received_fen=received.get(index, 0),
        )
        db.add(row)
        rows.append(row)
    db.flush()
    return rows


def add_membership(db, contract, company_id=COMPANY_A):
    row = Membership(org_id=ORG, site_id=SITE, company_id=company_id, contract_id=contract.id)
    db.add(row)
    db.flush()
    return row


@pytest.fixture()
def client(db):
    app = create_app()
    app.state.session_factory = lambda: db
    app.dependency_overrides[iam.get_principal] = lambda: iam.Principal(
        user_id=uuid.UUID("55555555-5555-4555-8555-555555555555"),
        org_id=ORG,
        site_id=SITE,
        permissions=frozenset({iam.MERGE_PERMISSION}),
    )
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()