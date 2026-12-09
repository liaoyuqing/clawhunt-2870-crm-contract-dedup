"""Contract de-duplication: scoring rules, merge service and report."""
from crm.dedup.contract import (
    REASON_BY_SCORE,
    score_pair,
    score_payload_against,
    find_duplicates,
)

__all__ = ["REASON_BY_SCORE", "score_pair", "score_payload_against", "find_duplicates"]
