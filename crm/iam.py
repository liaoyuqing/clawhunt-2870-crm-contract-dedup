"""S2-IAM dependency stub.

The IAM work order resolves the caller from the bearer token and injects
org_id / site_id (data scope). Until it ships, this stub reads three headers:

    X-IAM-User-Id          UUID of the caller (created_by / actor_id)
    X-IAM-Org-Id           UUID of the organisation data scope
    X-IAM-Site-Id          UUID of the site data scope
    X-IAM-Permissions      comma separated permission codes

and returns the same Principal object the real dependency will return.
Missing org/site scope is 403; a missing crm.contract.merge permission is
403 CRM_PERMISSION_DENIED. Tests drive it through FastAPI dependency
overrides, exactly as the integration will.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Header

MERGE_PERMISSION = "crm.contract.merge"


class IamError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 403):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    permissions: frozenset[str]

    def require(self, code: str) -> None:
        if code not in self.permissions:
            raise IamError("CRM_PERMISSION_DENIED", f"permission {code} required")


def _uuid(raw: str | None, header: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw or "")
    except ValueError as exc:
        raise IamError("CRM_IAM_SCOPE_MISSING", f"header {header} is missing or invalid") from exc


def get_principal(
    x_iam_user_id: str | None = Header(default=None, alias="X-IAM-User-Id"),
    x_iam_org_id: str | None = Header(default=None, alias="X-IAM-Org-Id"),
    x_iam_site_id: str | None = Header(default=None, alias="X-IAM-Site-Id"),
    x_iam_permissions: str | None = Header(default=None, alias="X-IAM-Permissions"),
) -> Principal:
    user_id = uuid.UUID(x_iam_user_id) if x_iam_user_id else uuid.uuid4()
    org_id = _uuid(x_iam_org_id, "X-IAM-Org-Id")
    site_id = _uuid(x_iam_site_id, "X-IAM-Site-Id")
    perms = frozenset(p.strip() for p in (x_iam_permissions or "").split(",") if p.strip())
    return Principal(user_id=user_id, org_id=org_id, site_id=site_id, permissions=perms)
