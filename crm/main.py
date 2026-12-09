"""FastAPI application factory.

The session factory is built lazily from DSH_CRM_DATABASE_URL on the first
request, so importing the module never needs a database. Tests pass their own
factory with app.state.session_factory = ...
"""
from __future__ import annotations

from fastapi import FastAPI

from crm.api.contracts_dedup import router as contracts_router


def _lazy_session_factory(app: FastAPI, scope: str = "main"):
    holder: dict = {}

    def factory():
        if scope not in holder:
            from crm.db import make_engine, make_session_factory

            holder[scope] = make_session_factory(make_engine())
        return holder[scope]()

    return factory


def create_app() -> FastAPI:
    app = FastAPI(title="CRM contracts", version="1.0.0")
    app.state.session_factory = _lazy_session_factory(app)
    app.include_router(contracts_router)

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    return app


app = create_app()
