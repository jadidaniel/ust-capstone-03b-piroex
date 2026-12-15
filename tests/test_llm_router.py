"""Router tests: the real Claude and HTTP clients run against fake network transports."""

import json
import logging
import os
import sys
import types

import anthropic
import httpx
import httpx2
import pytest

from app import llm_router
from app.llm_router import LLMUnavailableError, UnmaskedDataError, call_llm

CARD = "4111 1111 1111 1111"


def claude_reply(content, stop_reason="end_turn", status=200):
    return httpx2.Response(
        status,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-5",
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )


def claude_error(status, message="nope"):
    return httpx2.Response(
        status, json={"type": "error", "error": {"type": "api_error", "message": message}}
    )


def text(value):
    return {"type": "text", "text": value}


class FakeNetwork:
    """Answers for both providers and records what each one was sent."""

    def __init__(self):
        self.claude_requests = []
        self.ollama_requests = []
        self.claude = lambda: claude_reply([text("from claude")])
        self.ollama = lambda: httpx.Response(
            200, json={"message": {"content": "from ollama"}, "done_reason": "stop"}
        )

    def handle_claude(self, request):
        self.claude_requests.append(json.loads(request.content))
        return self.claude()

    def handle_ollama(self, request):
        self.ollama_requests.append((str(request.url), json.loads(request.content)))
        return self.ollama()


@pytest.fixture
def clock():
    return [1000.0]


@pytest.fixture
def net(monkeypatch, clock):
    network = FakeNetwork()
    for name in ("CLAUDE_MODEL", "OLLAMA_MODEL", "OLLAMA_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        llm_router,
        "_claude_client",
        lambda: anthropic.Anthropic(
            api_key="test",
            max_retries=0,
            http_client=anthropic.DefaultHttpxClient(
                transport=httpx2.MockTransport(network.handle_claude)
            ),
        ),
    )
    monkeypatch.setattr(
        llm_router,
        "_ollama_client",
        lambda: httpx.Client(transport=httpx.MockTransport(network.handle_ollama)),
    )
    monkeypatch.setattr(
        llm_router, "_breaker", llm_router.CircuitBreaker(clock=lambda: clock[0])
    )
    # Stand-in for Member 3's app/guardrails/pii.py
    pii = types.ModuleType("app.guardrails.pii")
    pii.find_sensitive = lambda value: ["CREDIT_CARD"] if CARD in value else []
    monkeypatch.setitem(sys.modules, "app.guardrails", types.ModuleType("app.guardrails"))
    monkeypatch.setitem(sys.modules, "app.guardrails.pii", pii)
    return network


def raise_timeout():
    raise httpx2.ReadTimeout("slow")


def raise_connection():
    raise httpx2.ConnectError("unreachable")


def test_claude_answers_first(net):
    result = call_llm("system", "user")
    assert (result.provider, result.model, result.text) == (
        "claude",
        "claude-sonnet-5-5",
        "from claude",
    )
    assert result.fallback_reason is None
    assert net.ollama_requests == []
    sent = net.claude_requests[0]
    assert sent["max_tokens"] == 4000
    assert sent["output_config"] == {"effort": "low"}
    assert "temperature" not in sent


def test_thinking_block_is_skipped(net):
    thinking = {"type": "thinking", "thinking": "", "signature": "s"}
    net.claude = lambda: claude_reply([thinking, text("part one "), text("part two")])
    assert call_llm("system", "user").text == "part one part two"


@pytest.mark.parametrize(
    ("claude", "reason"),
    [
        (lambda: claude_error(429), "RateLimitError:429"),
        (lambda: claude_error(500), "InternalServerError:500"),
        (lambda: claude_error(401), "AuthenticationError:401"),
        (lambda: claude_error(404), "NotFoundError:404"),
        (raise_timeout, "APITimeoutError"),
        (raise_connection, "APIConnectionError"),
        (lambda: claude_reply([], stop_reason="refusal"), "refusal"),
        (lambda: claude_reply([text("cut of")], stop_reason="max_tokens"), "max_tokens"),
        (
            lambda: claude_reply([text("cut of")], stop_reason="model_context_window_exceeded"),
            "model_context_window_exceeded",
        ),
        (lambda: claude_reply([]), "empty_reply"),
        (lambda: claude_reply(None), "malformed_reply"),
        (lambda: httpx2.Response(200, html="<html>log in</html>"), "malformed_reply"),
        (
            lambda: httpx2.Response(
                200, text="{broken", headers={"content-type": "application/json"}
            ),
            "malformed_reply",
        ),
    ],
)
def test_falls_back(net, claude, reason):
    net.claude = claude
    result = call_llm("system", "user")
    assert (result.provider, result.model, result.text) == (
        "ollama_fallback",
        "llama3.1:8b",
        "from ollama",
    )
    assert result.fallback_reason == reason


def test_missing_key_falls_back(net, monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("ANTHROPIC_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(llm_router, "_claude_client", lambda: anthropic.Anthropic(max_retries=0))
    result = call_llm("system", "user")
    assert (result.provider, result.fallback_reason) == ("ollama_fallback", "no_credentials")


def test_ollama_gets_the_same_prompts(net):
    net.claude = lambda: claude_error(500)
    call_llm("the rules", "the case")
    url, sent = net.ollama_requests[0]
    assert url == "http://localhost:11434/api/chat"
    assert sent["messages"] == [
        {"role": "system", "content": "the rules"},
        {"role": "user", "content": "the case"},
    ]
    assert sent["stream"] is False
    assert sent["options"] == {"num_predict": 4000, "num_ctx": 16384}


def test_ollama_address_without_path_works(net, monkeypatch):
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama:11434/")
    net.claude = lambda: claude_error(500)
    call_llm("system", "user")
    assert net.ollama_requests[0][0] == "http://ollama:11434/api/chat"


def test_breaker_opens_and_recovers(net, clock):
    net.claude = lambda: claude_error(500)
    for _ in range(3):
        call_llm("system", "user")
    assert call_llm("system", "user").fallback_reason == "circuit_open"
    assert len(net.claude_requests) == 3

    clock[0] += 60
    net.claude = lambda: claude_reply([text("back")])
    assert call_llm("system", "user").provider == "claude"
    assert call_llm("system", "user").provider == "claude"


def test_failed_retry_reopens_breaker(net, clock):
    net.claude = raise_timeout
    for _ in range(3):
        call_llm("system", "user")
    clock[0] += 60
    assert call_llm("system", "user").fallback_reason == "APITimeoutError"
    assert call_llm("system", "user").fallback_reason == "circuit_open"
    assert len(net.claude_requests) == 4


def test_only_one_caller_retries_after_the_cooldown(clock):
    breaker = llm_router.CircuitBreaker(clock=lambda: clock[0])
    for _ in range(3):
        breaker.record_outage()
    clock[0] += 60
    assert [breaker.allow() for _ in range(3)] == [True, False, False]


def test_refusal_shows_claude_is_reachable(net, clock):
    net.claude = lambda: claude_error(500)
    for _ in range(3):
        call_llm("system", "user")
    clock[0] += 60
    net.claude = lambda: claude_reply([], stop_reason="refusal")
    call_llm("system", "user")
    net.claude = lambda: claude_reply([text("back")])
    assert call_llm("system", "user").provider == "claude"


def test_success_resets_the_failure_count(net):
    for claude in (lambda: claude_error(500), lambda: claude_reply([text("ok")])):
        net.claude = claude
        call_llm("system", "user")
        call_llm("system", "user")
    net.claude = lambda: claude_error(500)
    call_llm("system", "user")
    assert call_llm("system", "user").fallback_reason == "InternalServerError:500"


def test_wrong_key_does_not_open_breaker(net):
    net.claude = lambda: claude_error(401)
    for _ in range(4):
        call_llm("system", "user")
    assert len(net.claude_requests) == 4


@pytest.mark.parametrize("prompts", [("system", f"card {CARD}"), (f"card {CARD}", "user")])
def test_unmasked_prompt_is_refused(net, prompts):
    with pytest.raises(UnmaskedDataError) as error:
        call_llm(*prompts)
    assert CARD not in str(error.value)
    assert net.claude_requests == net.ollama_requests == []


def test_missing_masking_code_refuses_everything(net, monkeypatch):
    monkeypatch.setitem(sys.modules, "app.guardrails.pii", None)
    with pytest.raises(UnmaskedDataError):
        call_llm("system", "user")
    assert net.claude_requests == net.ollama_requests == []


def test_crashing_masking_code_refuses_everything(net, monkeypatch):
    def crash(value):
        raise ValueError(f"cannot read {value}")

    monkeypatch.setattr(sys.modules["app.guardrails.pii"], "find_sensitive", crash)
    with pytest.raises(UnmaskedDataError) as error:
        call_llm("system", "secret case details")
    assert "secret" not in str(error.value)
    assert error.value.__suppress_context__
    assert net.claude_requests == net.ollama_requests == []


def test_prompt_too_long_for_ollama_is_refused(net):
    net.claude = lambda: claude_error(500)
    with pytest.raises(LLMUnavailableError, match="Ollama: prompt_too_long"):
        call_llm("system", "x" * 30_000)
    assert net.ollama_requests == []


def test_debug_logging_has_no_prompt_text(net, caplog):
    with caplog.at_level(logging.DEBUG):
        call_llm("system", "secret case details")
    assert "secret" not in caplog.text


def test_reason_has_no_prompt_text(net):
    net.claude = lambda: claude_error(400, message="bad prompt: secret case details")
    assert call_llm("system", "secret case details").fallback_reason == "BadRequestError:400"


def raise_ollama_down():
    raise httpx.ConnectError("secret case details")


@pytest.mark.parametrize(
    "ollama",
    [
        raise_ollama_down,
        lambda: httpx.Response(404, json={"error": "model not found"}),
        lambda: httpx.Response(200, text="not json"),
        lambda: httpx.Response(200, json={"message": {"content": ""}}),
        lambda: httpx.Response(200, json={"message": {"content": None}}),
        lambda: httpx.Response(200, json={"message": {"content": "cut of"}, "done": False}),
        lambda: httpx.Response(
            200, json={"message": {"content": "cut of"}, "done_reason": "length"}
        ),
    ],
)
def test_both_down(net, ollama):
    net.claude = lambda: claude_error(500)
    net.ollama = ollama
    with pytest.raises(LLMUnavailableError) as error:
        call_llm("system", "secret case details")
    assert "InternalServerError:500" in str(error.value)
    assert "secret" not in str(error.value)
    # The original error could quote the prompt, so it must not show in tracebacks.
    assert error.value.__context__ is None or error.value.__suppress_context__


def test_real_clients_use_planned_limits(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    claude = llm_router._claude_client()
    assert (claude.timeout, claude.max_retries) == (60.0, 0)
    assert llm_router._ollama_client().timeout.read == 120.0


def test_missing_ollama_model_shows_404(net):
    net.claude = lambda: claude_error(500)
    net.ollama = lambda: httpx.Response(404, json={"error": "model not found"})
    with pytest.raises(LLMUnavailableError, match="Ollama: HTTPStatusError:404"):
        call_llm("system", "user")
