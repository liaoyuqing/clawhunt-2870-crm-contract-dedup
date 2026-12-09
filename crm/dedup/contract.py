"""Duplicate detection rules for CRM contracts (S2-CRM-039).

Four rules, highest score wins (ties broken R1 > R2 > R3 > R4):

  R1  esign_flow_id equal                 -> 100
  R2  contract_no normalised equal        ->  95   (strip '-', upper-case)
  R3  same company + period overlap + amount_fen equal          -> 90
  R4  same company + period overlap + |da-db|*100 <= min(a,b)   -> 70

R4 is pure integer arithmetic on the smaller amount of the pair (the spec's
"larger amount" read as "the amount involved", band = gap <= 1% of min): the
1% edge matches, 1.01% does not (10000 vs 10100 -> 70 on the low side; 10000
vs 10101 -> no match, as the acceptance criterion pins). Floats are never used,
so large amounts cannot drift.

R1/R2 are identity rules: they match regardless of company and period. Rules
that would demote a *stronger* hit are skipped, i.e. R3 (equal amount) is not
considered when R1 or R2 already matched, because equal amounts on a signed
flow id must not read as 90.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Iterable, Protocol, Sequence

SCORE_ESIGN_FLOW = 100
SCORE_CONTRACT_NO = 95
SCORE_AMOUNT_EQUAL = 90
SCORE_AMOUNT_NEAR = 70

REASON_BY_SCORE = {
    SCORE_ESIGN_FLOW: "esign_flow_id",
    SCORE_CONTRACT_NO: "contract_no",
    SCORE_AMOUNT_EQUAL: "amount_equal",
    SCORE_AMOUNT_NEAR: "amount_within_1pct",
}
RULE_ORDER = {
    "esign_flow_id": 0,
    "contract_no": 1,
    "amount_equal": 2,
    "amount_within_1pct": 3,
}


class ContractView(Protocol):
    """The attributes the rules need; satisfied by ORM rows and dataclasses."""

    company_id: object
    contract_no: str | None
    esign_flow_id: str | None
    amount_fen: int
    start_date: date | None
    end_date: date | None


def normalize_contract_no(value: str | None) -> str | None:
    if value is None:
        return None
    norm = value.replace("-", "").strip().upper()
    return norm or None


def periods_overlap(
    start_a: date | None, end_a: date | None, start_b: date | None, end_b: date | None
) -> bool:
    """Closed-interval overlap; touching end points count; missing dates never match."""
    if start_a is None or end_a is None or start_b is None or end_b is None:
        return False
    return start_a <= end_b and start_b <= end_a


def inside_one_percent_band(amount_a: int, amount_b: int) -> bool:
    """An absolute gap of at most 1% of the smaller amount -- integers only.

    The work order writes "gap x 100 <= larger amount" but pins 10 000 vs
    10 101 to NOT match (1.01%); the only reading that satisfies that boundary
    and keeps 10 000 vs 10 100 (1.00%) matching is the band around the smaller
    amount: |a-b| <= floor(1% of min(a,b)). No float is ever used.
    """
    amount_a = int(amount_a)
    amount_b = int(amount_b)
    gap = abs(amount_a - amount_b)
    smaller = amount_a if amount_a <= amount_b else amount_b
    if smaller < 0:
        return False
    return gap * 100 <= smaller

def _same_esign_flow(a: ContractView, b: ContractView) -> bool:
    left = (getattr(a, "esign_flow_id", None) or "").strip()
    right = (getattr(b, "esign_flow_id", None) or "").strip()
    return bool(left) and left == right


def _same_contract_no(a: ContractView, b: ContractView) -> bool:
    left = normalize_contract_no(getattr(a, "contract_no", None))
    right = normalize_contract_no(getattr(b, "contract_no", None))
    return left is not None and left == right


SCORE_BY_REASON = {reason: score for score, reason in REASON_BY_SCORE.items()}


@dataclass(frozen=True)
class DuplicateHit:
    """One duplicate candidate: which contract, which score, which rule fired."""

    contract_id: object
    score: int
    reason: str


def matched_rules(a: ContractView, b: ContractView) -> list[str]:
    """Every rule reason that fires for the pair (strongest first)."""
    reasons: list[str] = []
    if _same_esign_flow(a, b):
        reasons.append(REASON_BY_SCORE[SCORE_ESIGN_FLOW])
    if _same_contract_no(a, b):
        reasons.append(REASON_BY_SCORE[SCORE_CONTRACT_NO])
    if reasons:
        return reasons
    same_company = str(getattr(a, "company_id", None)) == str(getattr(b, "company_id", None))
    overlap = periods_overlap(
        getattr(a, "start_date", None),
        getattr(a, "end_date", None),
        getattr(b, "start_date", None),
        getattr(b, "end_date", None),
    )
    if not (same_company and overlap):
        return reasons
    amount_a, amount_b = int(a.amount_fen), int(b.amount_fen)
    if amount_a == amount_b:
        reasons.append(REASON_BY_SCORE[SCORE_AMOUNT_EQUAL])
    elif inside_one_percent_band(amount_a, amount_b):
        reasons.append(REASON_BY_SCORE[SCORE_AMOUNT_NEAR])
    return reasons


def score_pair(a: ContractView, b: ContractView) -> int:
    """Return the highest matching score (0 when no rule fires)."""
    reasons = matched_rules(a, b)
    if not reasons:
        return 0
    return max(SCORE_BY_REASON[r] for r in reasons)


def score_payload_against(payload: ContractView, candidate: ContractView) -> DuplicateHit | None:
    """Score one stored contract against a not-yet-saved contract payload."""
    reasons = matched_rules(payload, candidate)
    if not reasons:
        return None
    best = min(reasons, key=lambda r: RULE_ORDER[r])
    return DuplicateHit(
        contract_id=getattr(candidate, "id", None),
        score=SCORE_BY_REASON[best],
        reason=best,
    )


def find_duplicates(
    candidates: Iterable[ContractView], payload: ContractView, threshold: int = 0
) -> list[DuplicateHit]:
    """Score every candidate against a new-contract payload

    (POST /duplicate-check). Results are sorted score desc, then contract id.
    """
    hits = [h for h in (score_payload_against(payload, c) for c in candidates) if h is not None]
    hits = [h for h in hits if h.score > threshold]
    hits.sort(key=lambda h: (-h.score, str(h.contract_id)))
    return hits


def pair_key(left_id: object, right_id: object) -> tuple[str, str]:
    """Unordered pair identity so one pair is reported once."""
    a, b = str(left_id), str(right_id)
    return (a, b) if a <= b else (b, a)


def all_pairs(rows: Sequence[ContractView]) -> Iterable[tuple[ContractView, ContractView]]:
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            yield rows[i], rows[j]

# the per-fen 1% band, kept as a thin alias so callers read as in the spec
amounts_within_one_percent = inside_one_percent_band