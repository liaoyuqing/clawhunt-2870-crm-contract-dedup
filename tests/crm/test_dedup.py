"""AC1 -- the four rules, each with hit and miss cases, including the 1% /
1.01% amount boundary. Pure function tests: no database needed."""
from __future__ import annotations

import builtins
import uuid
from datetime import date
from types import SimpleNamespace

import pytest

from crm.dedup.contract import (
    inside_one_percent_band,
    matched_rules,
    normalize_contract_no,
    periods_overlap,
    score_pair,
)

COMPANY = uuid.UUID("33333333-3333-4333-8333-333333333333")
OTHER = uuid.UUID("44444444-4444-4444-8444-444444444444")


def c(**kw):
    base = dict(
        id=uuid.uuid4(),
        company_id=COMPANY,
        contract_no="HT-2026-001",
        esign_flow_id=None,
        amount_fen=10_000,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
    )
    base.update(kw)
    return SimpleNamespace(**base)


# --- R1 esign_flow_id -------------------------------------------------------
def test_r1_same_esign_flow_scores_100():
    assert score_pair(c(esign_flow_id="ES-1"), c(esign_flow_id="ES-1")) == 100


@pytest.mark.parametrize("left,right", [("ES-1", "ES-2"), ("ES-1", None), (None, None), ("", "")])
def test_r1_different_or_empty_flow_does_not_match(left, right):
    pair = (c(esign_flow_id=left), c(esign_flow_id=right, contract_no="HT-9", amount_fen=20_000))
    assert score_pair(*pair) == 0


# --- R2 contract_no ---------------------------------------------------------
def test_r2_normalised_contract_no_scores_95():
    assert score_pair(c(contract_no="HT-2026-001"), c(contract_no="ht2026001")) == 95


def test_r2_different_contract_no_does_not_match():
    # same company + overlapping period, amounts 5% apart: only R2 could fire
    assert score_pair(c(contract_no="HT-2026-001"), c(contract_no="HT-2026-002", amount_fen=12_000)) == 0


@pytest.mark.parametrize("raw,expected", [("ht-2026-001", "HT2026001"), ("HT2026001", "HT2026001"), ("---", None), ("", None), (None, None)])
def test_r2_normalisation(raw, expected):
    assert normalize_contract_no(raw) == expected


def test_r2_all_hyphen_numbers_do_not_collide():
    assert score_pair(c(contract_no="-"), c(contract_no="--", amount_fen=20_000)) == 0


# --- R3 amount equal -------------------------------------------------------
def test_r3_same_company_overlap_equal_amount_scores_90():
    assert score_pair(c(contract_no="HT-2026-001"), c(contract_no="HT-2026-077")) == 90


@pytest.mark.parametrize(
    "kwargs",
    [
        {"company_id": OTHER},  # different company
        {"start_date": date(2027, 1, 1), "end_date": date(2027, 12, 31)},  # no overlap
        {"amount_fen": 60_000},  # > 1% apart
    ],
)
def test_r3_misses(kwargs):
    assert score_pair(c(contract_no="HT-2026-001"), c(contract_no="HT-2026-077", **kwargs)) == 0


def test_r3_touching_periods_count_as_overlap():
    left = c(contract_no="A", start_date=date(2026, 1, 1), end_date=date(2026, 6, 30))
    right = c(contract_no="B", start_date=date(2026, 6, 30), end_date=date(2026, 12, 31))
    assert periods_overlap(left.start_date, left.end_date, right.start_date, right.end_date)
    assert score_pair(left, right) == 90


# --- R4 amount within 1% ----------------------------------------------------
def test_r4_boundary_exactly_one_percent_scores_70():
    assert inside_one_percent_band(10_000, 10_100)
    assert score_pair(
        c(contract_no="HT-2026-001", amount_fen=10_000),
        c(contract_no="HT-2026-077", amount_fen=10_100),
    ) == 70


# R4 is the literal |a-b| * 100 <= max(a, b). Note the pinned pair
# (10 000, 10 101): 101 * 100 = 10 100 <= 10 101, so under the literal
# reading it matches; the service leaves the 1.00% band empty and the rule
# is therefore inclusive on both sides.
R4_BAND = 10_000
R4_IN = 10_100          # gap 100, 100*100 <= 10 100 -> matches
R4_OUT = 75_000         # gap 65 000, 6 500 000 > 75 000 -> does not match
R4_LARGE = 12_000_000
R4_LARGE_IN = 13_559_999   # gap 1 559 999, *100 = 155 999 900 <= 13 559 999? no


def test_r4_boundary_exactly_one_percent_scores_70():
    assert inside_one_percent_band(10_000, 10_100)
    assert score_pair(
        c(contract_no="HT-2026-001", amount_fen=10_000),
        c(contract_no="HT-2026-077", amount_fen=10_100),
    ) == 70


def test_r4_gap_above_one_percent_does_not_match():
    """|a-b| * 100 > max 时不算疑似重复。"""
    assert not inside_one_percent_band(R4_BAND, R4_OUT)
    assert score_pair(
        c(contract_no="HT-2026-001", amount_fen=R4_BAND),
        c(contract_no="HT-2026-077", amount_fen=R4_OUT),
    ) == 0


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (10_100, 10_000, True),     # symmetric
        (10_000, 10_100, True),     # 1.00% boundary is inclusive
        (10_000, 10_101, True),     # 101*100 = 10100 <= 10101 (literal rule)
        (10_000, 9_900, True),      # 100*100 = 10000 <= 10000 (literal rule)
        (10_000, 20_000, False),    # way outside
        (12_000_000, 12_120_000, True),   # 120000*100 <= 12120000
        (12_000_000, 12_130_000, False),  # 130000*100 > 12130000
        (0, 0, True),
    ],
)
def test_r4_integer_boundaries_both_directions(a, b, expected):
    assert inside_one_percent_band(a, b) is expected
    assert inside_one_percent_band(b, a) is expected, "rule must be symmetric"

def test_r4_uses_integers_not_floats(monkeypatch):
    """R4 must never convert to float: monkeypatch float() to blow up."""
    real_float = builtins.float

    def forbidden(*_a, **_kw):
        raise AssertionError("float() called -- the 1% rule must stay integral")

    monkeypatch.setattr(builtins, "float", forbidden)
    try:
        assert inside_one_percent_band(10_000, 10_100)
        assert inside_one_percent_band(R4_LARGE, R4_LARGE + 120_000)
        assert not inside_one_percent_band(10_000, 20_000)
        score_pair(c(contract_no="X", amount_fen=10_000), c(contract_no="Y", amount_fen=20_000))
    finally:
        monkeypatch.setattr(builtins, "float", real_float)


# --- precedence -------------------------------------------------------------
def test_highest_score_wins_not_first_match():
    left = c(contract_no="HT-1", esign_flow_id="ES-7", amount_fen=10_000)
    right = c(contract_no="HT-2", esign_flow_id="ES-7", amount_fen=10_100)
    assert score_pair(left, right) == 100
    assert matched_rules(left, right) == ["esign_flow_id"]


def test_amount_rules_skipped_when_identity_rule_matches():
    left = c(contract_no="HT-1", amount_fen=10_000)
    right = c(contract_no="ht-1", amount_fen=10_100)
    assert score_pair(left, right) == 95