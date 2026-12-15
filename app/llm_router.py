"""The only place that calls an LLM: Claude first, local Ollama as the fallback.

Prompts must already be masked. Errors and fallback reasons never carry prompt text.
"""

import logging
import os
import threading
import time
from collections.abc import Callable

import anthropic
import httpx

from app.contracts import LLMResult

logger = logging.getLogger(__name__)
# At DEBUG level the SDK logs whole requests, prompts included.
logging.getLogger("anthropic").setLevel(logging.INFO)

# Claude's and Ollama's limits together keep one call within the 3-minute target.
CLAUDE_TIMEOUT_SECONDS = 60.0
OLLAMA_TIMEOUT_SECONDS = 120.0
# Ollama silently drops the start of a prompt that does not fit its context window.
OLLAMA_CONTEXT_TOKENS = 16384
# Cautious: transaction IDs and times use more tokens per character than plain English.
BYTES_PER_TOKEN = 2


class UnmaskedDataError(Exception):
    """The prompt holds sensitive data, or it could not be checked."""


class LLMUnavailableError(Exception):
    """Neither Claude nor Ollama produced a usable answer."""


class _ClaudeFailed(Exception):
    """reachable is None when Claude was never contacted."""

    def __init__(self, reason: str, reachable: bool | None = None):
        super().__init__(reason)
        self.reason = reason
        self.reachable = reachable


class CircuitBreaker:
    """Skips Claude for a while after repeated outages, then lets one call try again."""

    def __init__(
        self,
        max_failures: int = 3,
        cooldown_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._max_failures = max_failures
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._failures = 0
        self._retry_at = 0.0
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self._failures < self._max_failures:
                return True
            if self._clock() < self._retry_at:
                return False
            # This caller is the single retry; everyone else waits another cooldown.
            self._retry_at = self._clock() + self._cooldown
            return True

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0

    def record_outage(self) -> None:
        with self._lock:
            self._failures += 1
            self._retry_at = self._clock() + self._cooldown


_breaker = CircuitBreaker()


def call_llm(system_prompt: str, user_prompt: str, max_tokens: int = 4000) -> LLMResult:
    """Return Claude's answer, or Ollama's when Claude cannot give a usable one."""
    _require_masked(system_prompt, user_prompt)
    try:
        return _ask_claude(system_prompt, user_prompt, max_tokens)
    except _ClaudeFailed as failure:
        reason = failure.reason
    logger.warning("Claude unavailable (%s), using Ollama", reason)
    return _ask_ollama(system_prompt, user_prompt, max_tokens, reason)


def _require_masked(*prompts: str) -> None:
    try:
        from app.guardrails.pii import find_sensitive
    except ImportError:
        raise UnmaskedDataError("Masking code is missing, so no prompt can be sent") from None
    try:
        found = sorted({entity for prompt in prompts for entity in find_sensitive(prompt)})
    except Exception as error:
        raise UnmaskedDataError(f"Masking check failed: {type(error).__name__}") from None
    if found:
        raise UnmaskedDataError(f"Prompt contains unmasked data: {', '.join(found)}")


def _claude_client() -> anthropic.Anthropic:
    return anthropic.Anthropic(timeout=CLAUDE_TIMEOUT_SECONDS, max_retries=0)


def _ollama_client() -> httpx.Client:
    return httpx.Client(timeout=OLLAMA_TIMEOUT_SECONDS)


def _ask_claude(system_prompt: str, user_prompt: str, max_tokens: int) -> LLMResult:
    if not _breaker.allow():
        raise _ClaudeFailed("circuit_open")
    try:
        result = _request_claude(system_prompt, user_prompt, max_tokens)
    except _ClaudeFailed as failure:
        if failure.reachable:
            _breaker.record_success()
        elif failure.reachable is False:
            _breaker.record_outage()
        raise
    _breaker.record_success()
    return result


def _request_claude(system_prompt: str, user_prompt: str, max_tokens: int) -> LLMResult:
    model = os.getenv("CLAUDE_MODEL") or "claude-sonnet-5-5"
    try:
        with _claude_client() as client:
            message = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                output_config={"effort": "low"},
                system=system_prompt,
                messages=[{"role": "user", "content": user_prompt}],
            )
    except anthropic.APIStatusError as error:
        reachable = error.status_code != 429 and error.status_code < 500
        raise _ClaudeFailed(f"{type(error).__name__}:{error.status_code}", reachable) from None
    except anthropic.APIConnectionError as error:
        raise _ClaudeFailed(type(error).__name__, reachable=False) from None
    except anthropic.AnthropicError as error:
        raise _ClaudeFailed(type(error).__name__) from None
    except TypeError as error:
        # The SDK raises a plain TypeError when no key or sign-in is configured.
        if "authentication method" not in str(error):
            raise
        raise _ClaudeFailed("no_credentials") from None
    except ValueError:
        raise _ClaudeFailed("malformed_reply", reachable=False) from None

    # A proxy or login page can answer with something that is not a Claude message.
    if not isinstance(message, anthropic.types.Message) or not isinstance(message.content, list):
        raise _ClaudeFailed("malformed_reply", reachable=False)
    if message.stop_reason not in ("end_turn", "stop_sequence"):
        raise _ClaudeFailed(message.stop_reason or "malformed_reply", reachable=True)
    text = "".join(block.text for block in message.content if block.type == "text")
    if not text.strip():
        raise _ClaudeFailed("empty_reply", reachable=True)
    return LLMResult(provider="claude", model=model, text=text)


def _ask_ollama(
    system_prompt: str, user_prompt: str, max_tokens: int, fallback_reason: str
) -> LLMResult:
    model = os.getenv("OLLAMA_MODEL") or "llama3.1:8b"
    prompt_bytes = len((system_prompt + user_prompt).encode())
    if prompt_bytes / BYTES_PER_TOKEN + max_tokens > OLLAMA_CONTEXT_TOKENS:
        raise _unavailable(fallback_reason, "prompt_too_long")
    try:
        with _ollama_client() as client:
            response = client.post(
                _ollama_chat_url(),
                json={
                    "model": model,
                    "stream": False,
                    "options": {"num_predict": max_tokens, "num_ctx": OLLAMA_CONTEXT_TOKENS},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
        response.raise_for_status()
        body = response.json()
        text = body["message"]["content"]
    except httpx.HTTPStatusError as error:
        # 404 usually means the model has not been pulled.
        status = error.response.status_code
        raise _unavailable(fallback_reason, f"HTTPStatusError:{status}") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError) as error:
        raise _unavailable(fallback_reason, type(error).__name__) from None
    if not isinstance(text, str):
        raise _unavailable(fallback_reason, "malformed_reply")
    if body.get("done_reason") == "length" or body.get("done") is False:
        raise _unavailable(fallback_reason, "cut_off_reply")
    if not text.strip():
        raise _unavailable(fallback_reason, "empty_reply")
    return LLMResult(
        provider="ollama_fallback", model=model, text=text, fallback_reason=fallback_reason
    )


def _unavailable(claude_reason: str, ollama_reason: str) -> LLMUnavailableError:
    return LLMUnavailableError(
        f"No LLM available. Claude: {claude_reason}. Ollama: {ollama_reason}"
    )


def _ollama_chat_url() -> str:
    url = (os.getenv("OLLAMA_BASE_URL") or "http://localhost:11434").rstrip("/")
    return url if url.endswith("/api/chat") else f"{url}/api/chat"
