"""Interface stubs for work orders this module depends on.

record_change belongs to the audit-log work order (S2-AUDIT). Until it is
merged into the core team's tree this module keeps a no-op stub that returns
the payload it would have persisted, so the merge transaction can assert the
call without depending on another ticket. Replace by wiring crm.audit.
record_change in crm/api/contracts_dedup.py -- the call signature is fixed.
"""
from __future__ import annotations

from typing import Any


def record_change(
    *,
    session: Any,
    entity: str,
    action: str,
    entity_id: Any,
    actor_id: Any = None,
    payload: dict | None = None,
) -> dict:
    """No-op stub: returns the would-be audit event, writes nothing."""
    return {
        "entity": entity,
        "action": action,
        "entity_id": str(entity_id) if entity_id is not None else None,
        "actor_id": str(actor_id) if actor_id is not None else None,
        "payload": dict(payload or {}),
        "stub": True,
    }
