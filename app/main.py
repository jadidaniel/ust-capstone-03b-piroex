"""HTTP API: open an investigation, read it, and record a compliance officer's decision.

Nothing here files a SAR or freezes an account. Approval only changes the case status.
Error messages and logs name the kind of failure, never case data.
"""

import logging
import re
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from app import case_store
from app.contracts import (
    AccountNotFoundError,
    Decision,
    InvestigationResult,
    NotAuthenticatedError,
)
from app.llm_router import LLMUnavailableError, UnmaskedDataError, call_llm

logger = logging.getLogger(__name__)


class User(Protocol):
    user_id: str
    role: str
    allowed_accounts: list[str]


class InvestigationRequest(BaseModel):
    account_id: str = Field(min_length=1, max_length=40)
    days: int = Field(default=30, ge=1, le=365)


class DecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    reason: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]


class SmokeTestResult(BaseModel):
    status: Literal["ok"] = "ok"
    provider: str
    model: str
    fallback_reason: str | None


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    load_dotenv()
    yield


app = FastAPI(title="AML/KYC Investigation Assistant", lifespan=lifespan)


@app.middleware("http")
async def hide_unexpected_errors(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Stop errors before the server logs them, because their messages can hold case data."""
    try:
        return await call_next(request)
    except Exception as error:
        _log_error("Request failed", error)
        return JSONResponse({"detail": "Something went wrong."}, status_code=500)


@app.exception_handler(RequestValidationError)
def invalid_request(_: Request, error: RequestValidationError) -> JSONResponse:
    """Say which field is wrong without repeating its value, as FastAPI does by default."""
    detail = [{"loc": item["loc"], "msg": item["msg"]} for item in error.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


def signed_in_user(authorization: Annotated[str | None, Header()] = None) -> User:
    try:
        from app.guardrails.auth import current_user
    except ImportError as error:
        _log_error("Sign-in is not available", error)
        raise HTTPException(503, "Sign-in is not available.") from None
    try:
        if authorization is None:
            raise NotAuthenticatedError
        return current_user(authorization)
    except NotAuthenticatedError:
        raise HTTPException(
            401, "Sign in to continue.", headers={"WWW-Authenticate": "Bearer"}
        ) from None


SignedIn = Annotated[User, Depends(signed_in_user)]


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/v1/investigations", status_code=201)
def open_investigation(request: InvestigationRequest, user: SignedIn) -> InvestigationResult:
    if user.role != "investigator" or request.account_id not in user.allowed_accounts:
        raise HTTPException(403, "You do not have access to investigate this account.")
    try:
        from app.agents.graph import run_investigation
        from app.guardrails.pii import find_sensitive
    except ImportError as error:
        _log_error("Agents or masking are not available", error)
        raise HTTPException(503, "Investigations are not available.") from None
    try:
        case = run_investigation(request.account_id, request.days, user.user_id)
        # Validate again: Pydantic's model_copy can switch off the safety flags unchecked.
        case = InvestigationResult.model_validate(case.model_dump())
        _check_new_case(case, request.account_id, user.user_id)
        if find_sensitive(" | ".join(_texts_in(case.model_dump()))):
            raise UnmaskedDataError("The agents returned unmasked data")
        case_store.save(case)
    except AccountNotFoundError:
        raise HTTPException(404, "Account not found.") from None
    except LLMUnavailableError:
        raise HTTPException(503, "No AI model is available. Try again later.") from None
    except Exception as error:
        _log_error("Investigation failed", error)
        raise HTTPException(500, "The investigation failed. Nothing was saved.") from None
    return case


@app.get("/api/v1/investigations/{case_id}")
def read_investigation(case_id: str, user: SignedIn) -> InvestigationResult:
    case = case_store.load(case_id)
    may_read = case is not None and (
        user.role == "compliance_officer" or case.investigator_id == user.user_id
    )
    if not may_read:
        # Same answer either way, so nobody can probe for other people's cases.
        raise HTTPException(404, "Case not found.")
    return case


@app.post("/api/v1/investigations/{case_id}/decision")
def decide_investigation(
    case_id: str, request: DecisionRequest, user: SignedIn
) -> InvestigationResult:
    if user.role != "compliance_officer":
        raise HTTPException(403, "Only a compliance officer can decide a case.")
    case = case_store.load(case_id)
    if case is None:
        raise HTTPException(404, "Case not found.")
    if case.investigator_id == user.user_id:
        raise HTTPException(403, "You opened this case, so someone else must decide it.")
    try:
        from app.guardrails.pii import mask_text
    except ImportError as error:
        _log_error("Masking is not available", error)
        raise HTTPException(503, "Masking is not available, so nothing was saved.") from None
    decision = Decision(
        decision=request.decision,
        reason=mask_text(request.reason),
        decided_by=user.user_id,
        decided_at=datetime.now(UTC),
    )
    decided = case_store.record_decision(case, decision)
    if decided is None:
        raise HTTPException(409, "This case is not waiting for a decision.")
    return decided


@app.post("/api/v1/smoke-test")
def smoke_test(_: SignedIn) -> SmokeTestResult:
    """Make one harmless model call and report which provider answered."""
    try:
        answer = call_llm("You are a health check.", "Reply with the word OK.")
    except (LLMUnavailableError, UnmaskedDataError) as error:
        logger.error("Smoke test failed: %s", type(error).__name__)
        raise HTTPException(503, f"Smoke test failed: {type(error).__name__}") from None
    return SmokeTestResult(
        provider=answer.provider, model=answer.model, fallback_reason=answer.fallback_reason
    )


def _check_new_case(case: InvestigationResult, account_id: str, investigator_id: str) -> None:
    """Only a person can decide a case, so agents may not return one already decided."""
    if (
        case.status not in ("no_findings", "pending_review")
        or case.decision is not None
        or case.account_id != account_id
        or case.investigator_id != investigator_id
    ):
        raise ValueError("The agents returned a case that does not match the request")

    suspicious = bool(case.evidence or case.sanctions)
    if case.status == "no_findings" and (suspicious or case.draft):
        raise ValueError("A case with findings cannot be reported as clean")
    if case.status == "pending_review" and not (suspicious and case.draft):
        raise ValueError("A case for review needs findings and a draft")

    if case.draft:
        known = {item.txn_id for item in case.evidence}
        cited = set(case.draft.cited_txn_ids)
        in_text = set(re.findall(r"\bTXN-\w+", " ".join(_texts_in(case.draft.model_dump()))))
        if not (cited | in_text) <= known or (known and not cited):
            raise ValueError("The draft cites transactions that are not in the evidence")


def _texts_in(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict | list):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _texts_in(item)


def _log_error(what: str, error: Exception) -> None:
    """Log the kind of error and where it happened, never its message."""
    frames = traceback.extract_tb(error.__traceback__)
    where = f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "unknown"
    logger.error("%s: %s at %s", what, type(error).__name__, where)
