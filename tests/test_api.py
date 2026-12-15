"""API tests with stand-ins for Member 2's agents and Member 3's guardrails."""

import logging
import sys
import types
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from app.contracts import (
    AccountNotFoundError,
    InvestigationResult,
    LLMResult,
    NotAuthenticatedError,
    SanctionsMatch,
    SARDraft,
    TxnEvidence,
)
from app.llm_router import LLMUnavailableError, UnmaskedDataError

CASES = "/api/v1/investigations"
CARD = "4111 1111 1111 1111"


@dataclass
class User:
    user_id: str
    role: str
    allowed_accounts: list[str] = field(default_factory=list)


USERS = {
    "Bearer inv": User("inv-1", "investigator", ["ACC-9042", "ACC-0000"]),
    "Bearer inv2": User("inv-2", "investigator", ["ACC-9042"]),
    "Bearer officer": User("off-1", "compliance_officer"),
    "Bearer promoted": User("inv-1", "compliance_officer"),  # opened the case, then changed role
}


def current_user(authorization):
    if authorization not in USERS:
        raise NotAuthenticatedError
    return USERS[authorization]


def make_evidence(**overrides):
    fields = {
        "txn_id": "TXN-0101",
        "timestamp": "2026-12-01T09:32:00Z",
        "account_id": "ACC-9042",
        "counterparty": "Cash deposit",
        "amount": "9800.00",
        "currency": "USD",
        "typology": "structuring",
    }
    return TxnEvidence(**(fields | overrides))


def make_draft(**overrides):
    fields = dict.fromkeys(("who", "what", "when", "where", "why"), "w")
    return SARDraft(**(fields | {"cited_txn_ids": ["TXN-0101"]} | overrides))


MATCH = SanctionsMatch(counterparty="Orlov", listed_name="ORLOV", score=94)


def make_result(account_id="ACC-9042", investigator_id="inv-1", **overrides):
    fields = {
        "case_id": "CASE-1",
        "account_id": account_id,
        "investigator_id": investigator_id,
        "evidence": [make_evidence()],
        "sanctions": [],
        "draft": make_draft(),
        "llm": LLMResult(provider="claude", model="m", text="t"),
        "status": "pending_review",
    }
    return InvestigationResult(**(fields | overrides))


class Agents:
    """Stand-in for app/agents/graph.py; tests swap the behaviour."""

    def __init__(self):
        self.calls = []
        self.behave = lambda account, days, user: make_result(account, user)

    def run_investigation(self, account_id, days, investigator_id):
        self.calls.append((account_id, days, investigator_id))
        return self.behave(account_id, days, investigator_id)


@pytest.fixture
def agents(monkeypatch, tmp_path):
    fake = Agents()
    modules = {
        "app.agents": {},
        "app.agents.graph": {"run_investigation": fake.run_investigation},
        "app.guardrails": {},
        "app.guardrails.auth": {"current_user": current_user},
        "app.guardrails.pii": {
            "mask_text": lambda text: text.replace(CARD, "<CREDIT_CARD>"),
            "find_sensitive": lambda text: ["CREDIT_CARD"] if CARD in text else [],
        },
    }
    for name, contents in modules.items():
        module = types.ModuleType(name)
        vars(module).update(contents)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setenv("CASE_DB_PATH", str(tmp_path / "var/cases.db"))
    return fake


@pytest.fixture
def api(agents):
    return TestClient(main.app)


def as_user(name):
    return {"Authorization": f"Bearer {name}"}


def open_case(api, user="inv", account="ACC-9042", **body):
    return api.post(CASES, json={"account_id": account, **body}, headers=as_user(user))


def decide(api, user="officer", decision="approved", reason="Evidence checks out", case="CASE-1"):
    return api.post(
        f"{CASES}/{case}/decision",
        json={"decision": decision, "reason": reason},
        headers=as_user(user),
    )


def raises(error):
    def behave(*_):
        raise error

    return behave


def test_health_needs_no_login(api):
    assert api.get("/healthz").json() == {"status": "ok"}


@pytest.mark.parametrize("headers", [{}, as_user("stranger")])
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", CASES),
        ("GET", f"{CASES}/CASE-1"),
        ("POST", f"{CASES}/CASE-1/decision"),
        ("POST", "/api/v1/smoke-test"),
    ],
)
def test_no_token_is_401(api, agents, method, path, headers):
    response = api.request(method, path, headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert agents.calls == []


def test_missing_login_code_is_503(api, monkeypatch):
    monkeypatch.setitem(sys.modules, "app.guardrails.auth", None)
    assert open_case(api).status_code == 503


def test_investigator_opens_and_reads_a_case(api, agents):
    response = open_case(api, days=14)
    assert response.status_code == 201
    body = response.json()
    assert (body["status"], body["requires_compliance_hitl"]) == ("pending_review", True)
    assert agents.calls == [("ACC-9042", 14, "inv-1")]
    assert api.get(f"{CASES}/CASE-1", headers=as_user("inv")).json() == body


def test_default_period_is_30_days(api, agents):
    open_case(api)
    assert agents.calls[0][1] == 30


@pytest.mark.parametrize("days", [0, 366])
def test_silly_period_is_422(api, agents, days):
    assert open_case(api, days=days).status_code == 422
    assert agents.calls == []


def test_other_account_is_403(api, agents):
    assert open_case(api, account="ACC-1001").status_code == 403
    assert agents.calls == []


def test_officer_cannot_open_a_case(api, agents):
    assert open_case(api, user="officer").status_code == 403
    assert agents.calls == []


def test_unknown_account_is_404(api, agents):
    agents.behave = raises(AccountNotFoundError())
    assert open_case(api, account="ACC-0000").status_code == 404


def test_other_investigators_cannot_see_the_case(api):
    open_case(api)
    hidden = api.get(f"{CASES}/CASE-1", headers=as_user("inv2"))
    missing = api.get(f"{CASES}/CASE-2", headers=as_user("inv2"))
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json()


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_officer_decision_is_recorded(api, decision):
    open_case(api)
    body = decide(api, decision=decision, reason=f"  seen card {CARD}  ").json()
    assert body["status"] == decision
    assert body["requires_compliance_hitl"] is True
    record = body["decision"]
    assert record.pop("decided_at")
    assert record == {
        "decision": decision,
        "reason": "seen card <CREDIT_CARD>",
        "decided_by": "off-1",
    }
    assert api.get(f"{CASES}/CASE-1", headers=as_user("inv")).json()["status"] == decision


def test_investigator_cannot_approve(api):
    open_case(api)
    assert decide(api, user="inv2").status_code == 403


def test_cannot_approve_own_case(api):
    open_case(api)
    assert decide(api, user="promoted").status_code == 403


@pytest.mark.parametrize("decision", ["approved", "rejected"])
@pytest.mark.parametrize("reason", ["", "   "])
def test_decision_needs_reason(api, decision, reason):
    open_case(api)
    assert decide(api, decision=decision, reason=reason).status_code == 422


def test_validation_error_does_not_repeat_the_input(api):
    open_case(api)
    response = decide(api, decision=CARD)
    assert response.status_code == 422
    assert CARD not in response.text
    assert response.json()["detail"][0]["loc"] == ["body", "decision"]


def test_second_decision_is_409(api):
    open_case(api)
    decide(api, decision="rejected")
    assert decide(api, decision="approved").status_code == 409
    case = api.get(f"{CASES}/CASE-1", headers=as_user("officer")).json()
    assert case["status"] == case["decision"]["decision"] == "rejected"


def test_simultaneous_decisions_have_one_winner(api):
    open_case(api)
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: decide(api).status_code, range(8)))
    assert sorted(codes) == [200] + [409] * 7


def test_clean_case_has_nothing_to_decide(api, agents):
    agents.behave = lambda *_: make_result(
        status="no_findings", evidence=[], draft=None, llm=None
    )
    open_case(api)
    assert decide(api).status_code == 409


def test_unknown_case_is_404(api):
    assert decide(api, case="CASE-9").status_code == 404


def test_both_models_down_is_503(api, agents):
    agents.behave = raises(LLMUnavailableError("secret case details"))
    response = open_case(api)
    assert response.status_code == 503
    assert "secret" not in response.text


@pytest.mark.parametrize(
    "behave",
    [
        raises(UnmaskedDataError("secret case details")),
        raises(ValueError("secret case details")),
        lambda *_: make_result(status="approved"),
        lambda *_: make_result(account_id="ACC-1001"),
        lambda *_: make_result(investigator_id="someone-else"),
        # model_copy skips Pydantic's checks, so the API has to repeat them.
        lambda *_: make_result().model_copy(update={"requires_compliance_hitl": False}),
        lambda *_: make_result().model_copy(update={"ai_generated": False}),
        # Invented or missing citations
        lambda *_: make_result(draft=make_draft(cited_txn_ids=["TXN-0101", "TXN-9999"])),
        lambda *_: make_result(draft=make_draft(what="see TXN-9999")),
        lambda *_: make_result(draft=make_draft(cited_txn_ids=[])),
        # A status that contradicts the contents
        lambda *_: make_result(draft=None),
        lambda *_: make_result(evidence=[], draft=make_draft(cited_txn_ids=[])),
        lambda *_: make_result(status="no_findings", draft=None),
        lambda *_: make_result(status="no_findings", evidence=[], sanctions=[MATCH], draft=None),
        lambda *_: make_result(status="no_findings", evidence=[]),
        # Unmasked text
        lambda *_: make_result(draft=make_draft(who=f"paid by\n{CARD}")),
        lambda *_: make_result(evidence=[make_evidence(counterparty=CARD)]),
    ],
)
def test_bad_agent_result_is_500_and_not_saved(api, agents, caplog, behave):
    agents.behave = behave
    with caplog.at_level(logging.DEBUG):
        response = open_case(api)
    assert response.status_code == 500
    assert "secret" not in response.text + caplog.text
    assert api.get(f"{CASES}/CASE-1", headers=as_user("officer")).status_code == 404


def test_sanctions_only_case_needs_no_citation(api, agents):
    agents.behave = lambda *_: make_result(
        evidence=[], sanctions=[MATCH], draft=make_draft(cited_txn_ids=[])
    )
    assert open_case(api).status_code == 201


@pytest.mark.parametrize("path", ["", "/CASE-1/decision"])
def test_missing_masking_code_is_503(api, monkeypatch, path):
    if path:
        open_case(api)
    monkeypatch.setitem(sys.modules, "app.guardrails.pii", None)
    response = decide(api) if path else open_case(api)
    assert response.status_code == 503


@pytest.mark.parametrize("broken", ["masking", "sign-in", "storage"])
def test_unexpected_error_does_not_leak(agents, monkeypatch, caplog, broken):
    # The real server logs whatever escapes, so check the log as well as the response.
    api = TestClient(main.app, raise_server_exceptions=False)
    open_case(api)
    fail = raises(ValueError(f"cannot read {CARD}"))
    if broken == "masking":
        monkeypatch.setattr(sys.modules["app.guardrails.pii"], "mask_text", fail)
    elif broken == "sign-in":
        monkeypatch.setattr(sys.modules["app.guardrails.auth"], "current_user", fail)
    else:
        monkeypatch.setattr(main.case_store, "load", fail)
    with caplog.at_level(logging.DEBUG):
        response = decide(api)
    assert response.status_code == 500
    assert CARD not in response.text + caplog.text
    assert "ValueError" in caplog.text


def test_error_never_reaches_the_server_log(agents, monkeypatch):
    monkeypatch.setattr(main.case_store, "load", raises(ValueError(CARD)))
    # TestClient re-raises anything the server itself would have logged with a traceback.
    response = TestClient(main.app).get(f"{CASES}/CASE-1", headers=as_user("officer"))
    assert response.status_code == 500


def test_cases_are_kept_in_the_project_by_default(api, monkeypatch, tmp_path):
    monkeypatch.delenv("CASE_DB_PATH")
    monkeypatch.chdir(tmp_path)
    assert main.case_store.database_path() == Path(main.__file__).parents[1] / "var/cases.db"


def test_repeated_case_id_does_not_overwrite(api):
    open_case(api)
    decide(api)
    assert open_case(api).status_code == 500
    assert api.get(f"{CASES}/CASE-1", headers=as_user("officer")).json()["status"] == "approved"


def test_smoke_test_reports_who_answered(api, monkeypatch):
    answer = LLMResult(provider="ollama_fallback", model="m", text="OK", fallback_reason="r")
    monkeypatch.setattr(main, "call_llm", lambda *_: answer)
    response = api.post("/api/v1/smoke-test", headers=as_user("inv"))
    assert response.json() == {
        "status": "ok",
        "provider": "ollama_fallback",
        "model": "m",
        "fallback_reason": "r",
    }


@pytest.mark.parametrize("error", [LLMUnavailableError("x"), UnmaskedDataError("x")])
def test_smoke_test_fails_with_503(api, monkeypatch, error):
    monkeypatch.setattr(main, "call_llm", raises(error))
    assert api.post("/api/v1/smoke-test", headers=as_user("inv")).status_code == 503
