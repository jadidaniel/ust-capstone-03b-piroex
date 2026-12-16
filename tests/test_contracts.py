from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.contracts import InvestigationResult, SanctionsMatch, TxnEvidence


def make_evidence(**overrides) -> TxnEvidence:
    fields = {
        "txn_id": "TXN-0001",
        "timestamp": datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
        "account_id": "ACC-9042",
        "counterparty": "Cash deposit",
        "amount": "9800.10",
        "currency": "USD",
        "typology": "structuring",
    }
    return TxnEvidence(**(fields | overrides))


def make_result(**overrides) -> InvestigationResult:
    fields = {
        "case_id": "CASE-1",
        "account_id": "ACC-9042",
        "investigator_id": "inv-1",
        "evidence": [make_evidence()],
        "sanctions": [],
        "draft": None,
        "llm": None,
        "status": "no_findings",
    }
    return InvestigationResult(**(fields | overrides))


def test_hitl_cannot_be_disabled():
    assert make_result().requires_compliance_hitl is True
    with pytest.raises(ValidationError):
        make_result(requires_compliance_hitl=False)


def test_ai_label_cannot_be_removed():
    assert make_result().ai_generated is True
    with pytest.raises(ValidationError):
        make_result(ai_generated=False)


@pytest.mark.parametrize("field", ["requires_compliance_hitl", "ai_generated"])
def test_safety_flags_cannot_be_changed_later(field):
    result = make_result()
    with pytest.raises(ValidationError):
        setattr(result, field, False)


def test_amount_is_exact():
    evidence = make_evidence(amount="9800.10")
    assert evidence.amount == Decimal("9800.10")
    assert '"9800.10"' in evidence.model_dump_json()


def test_unknown_fields_are_rejected():
    with pytest.raises(ValidationError):
        make_evidence(card_number="not part of the contract")


@pytest.mark.parametrize("score", [-1, 101, float("nan")])
def test_sanctions_score_is_0_to_100(score):
    with pytest.raises(ValidationError):
        SanctionsMatch(counterparty="a", listed_name="b", score=score)
