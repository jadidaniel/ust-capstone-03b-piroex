"""Shared data contracts. Changing this file needs approval from all four members."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class NotAuthenticatedError(Exception):
    """Raised by current_user when the token is missing, invalid or expired."""


class AccountNotFoundError(Exception):
    """Raised by run_investigation when the ledger has no such account."""


class Contract(BaseModel):
    # Re-check values on assignment so the safety flags cannot be switched off later.
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class LLMResult(Contract):
    provider: Literal["claude", "ollama_fallback"]
    model: str
    text: str
    fallback_reason: str | None = None


class TxnEvidence(Contract):
    txn_id: str
    timestamp: datetime
    account_id: str
    counterparty: str
    amount: Decimal
    currency: str
    typology: Literal["structuring", "velocity", "mule", "round_trip"]


class SanctionsMatch(Contract):
    counterparty: str
    listed_name: str
    score: float = Field(ge=0, le=100)


class SARDraft(Contract):
    who: str
    what: str
    when: str
    where: str
    why: str
    cited_txn_ids: list[str]


class Decision(Contract):
    decision: Literal["approved", "rejected"]
    reason: str
    decided_by: str
    decided_at: datetime


class InvestigationResult(Contract):
    case_id: str
    account_id: str
    investigator_id: str
    evidence: list[TxnEvidence]
    sanctions: list[SanctionsMatch]
    draft: SARDraft | None  # None when there is nothing suspicious
    llm: LLMResult | None
    status: Literal["no_findings", "pending_review", "approved", "rejected"]
    decision: Decision | None = None  # set by the API when a compliance officer decides
    requires_compliance_hitl: Literal[True] = True
    ai_generated: Literal[True] = True
