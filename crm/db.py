"""Database session factory.

The DSN is read from the environment only (DSH_CRM_DATABASE_URL); nothing is
committed to the repository. Any SQLAlchemy URL works (psycopg3 against
PostgreSQL 16 in CI, sqlite+aiosqlite is not used -- the API is synchronous).
"""
from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

ENV_KEY = "DSH_CRM_DATABASE_URL"


def database_url() -> str:
    url = os.environ.get(ENV_KEY)
    if not url:
        raise RuntimeError(ENV_KEY + " is not set")
    return url


def make_engine(url: str | None = None, **kwargs):
    return create_engine(url or database_url(), future=True, pool_pre_ping=True, **kwargs)


def make_session_factory(engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, future=True, expire_on_commit=False)

