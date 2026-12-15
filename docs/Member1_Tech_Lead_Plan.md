# Project 3: Fraud, AML & KYC Investigation Assistant

## Member 1 plan and execution: Tech Lead & Claude Architect

| Name | Email | GitHub |
|---|---|---|
| Minal Patil | via GitHub | [minal-gridx](https://github.com/minal-gridx) |

**Status:** plan written 15 December 2026, build in progress (see section 9).
**Spec:** `Project_03_FinServ_Fraud_AML_KYC_Investigator.docx`, with the Participant Helper Guide and the AI Guardrails resource list.

> For Claude Code: run this plan with superpowers:executing-plans or superpowers:subagent-driven-development. Read the spec first.

## 1. Goal

**The product:** an assistant that finds structuring, smurfing and mule patterns in a transaction ledger, screens names against a mock sanctions list, and drafts a SAR narrative. A Compliance Officer approves or rejects every draft.

**My part:** the Claude setup, the Claude-to-Ollama router, the shared contracts and the API that joins the team's work together.

**Targets from the spec**

- SAR investigation and drafting in under 3 minutes, down from 45.
- 100% of card numbers, IBANs, Aadhaar numbers and SSNs masked before any LLM call.
- Zero invented transaction IDs or amounts in a narrative.

## 2. Who owns what

Rows marked † are files the spec needs but assigns to nobody. The owner shown is my proposal for the kickoff.

| Member | Branch | Owns |
|---|---|---|
| **1: Tech Lead (me)** | `feat/api-core` | `CLAUDE.md`, `.claude/`, `app/llm_router.py`, `app/contracts.py`†, `app/main.py`†, `app/case_store.py`†, `.mcp.json`†, `scripts/`†, `requirements.txt`† |
| 2: Data & AML agents | `feat/agents-data`† | `app/agents/` (includes the LangGraph flow), `data/` |
| 3: FinCrime guardrails | `feat/guardrails-mcp` | `app/guardrails/`, `policies/`, `mcp_servers/`† |
| 4: UI & DevOps | `feat/ui-eval`, `feat/infra-deploy` | `ui/`, `tests/`, Docker and compose files |

Each member adds tests for their own code under `tests/`. Member 4 owns the two gate files, `test_guardrails_24.py` and `test_eval_gate.py`.

## 3. Corrections to the spec

Four things do not work as the spec describes them. I need the team to agree to these at kickoff.

| The spec says | The problem | What we do |
|---|---|---|
| Use `claude-sonnet-4-5` | Anthropic retired it on 30 November 2026, so every call would fall to Ollama | Use `claude-sonnet-5-5`, set by `CLAUDE_MODEL`. Confirm with the trainer |
| Ledger MCP is `@modelcontextprotocol/server-sqlite` | The package is not on npm | Member 3 writes a small read-only DuckDB server |
| A `PreToolUse` hook masks data | That hook sees what Claude sends to a tool, not what comes back, so ledger rows would arrive unmasked | Mask results in `PostToolUse`, and also inside the MCP server |
| The router reads `content[0].text` with a 1,200-token limit | The new model can return a thinking block first, and thinking counts toward the limit | Pick blocks by type, and allow 4,000 tokens |

## 4. Contracts to agree in hour 1

Nobody writes feature code until these are merged. They let all four of us work in parallel.

```python
# app/contracts.py  (Member 1)
class Contract(BaseModel):     # rejects unknown fields, re-checks values on assignment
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
    draft: SARDraft | None      # None when there is nothing suspicious
    llm: LLMResult | None
    status: Literal["no_findings", "pending_review", "approved", "rejected"]
    decision: Decision | None = None  # set by the API when a compliance officer decides
    requires_compliance_hitl: Literal[True] = True
    ai_generated: Literal[True] = True
```

| Function | Owner | Used by |
|---|---|---|
| `call_llm(system_prompt: str, user_prompt: str, max_tokens: int = 4000) -> LLMResult` | 1 | 2 |
| `run_investigation(account_id: str, days: int, investigator_id: str) -> InvestigationResult` in `app/agents/graph.py` | 2 | 1 |
| `mask_text(text: str) -> str` and `find_sensitive(text: str) -> list[str]` in `app/guardrails/pii.py`. `find_sensitive` returns entity types, never values | 3 | 1, 2 |
| `current_user(authorization: str) -> User` in `app/guardrails/auth.py`, where `User` has `user_id`, `role`, `allowed_accounts` | 3 | 1 |
| MCP server `ledger_db` with read-only tools `get_transactions`, `run_typology_checks`, `screen_counterparties` | 3 | 1 |

The MCP server lives at `mcp_servers/ledger_db.py`. Every tool takes `account_id: str` and `days: int`, masks its results and errors, and returns a list:

| MCP tool | Each item in the list |
|---|---|
| `get_transactions` | the `TxnEvidence` fields except `typology`, plus `direction`, `channel` and `note` |
| `run_typology_checks` | `typology`, `score` (0 to 100), `reason`, `evidence` (a list of `TxnEvidence`) |
| `screen_counterparties` | the `SanctionsMatch` fields |

Every tool returns an error, not an empty list, for an account that does not exist. Otherwise a mistyped ID looks like a clean account.

**Member 2:** the file `data/aml_rules/sar_guidelines.md` must keep that name.

**Member 3:**

- In the pinned `mcp` 2.3.0, `FastMCP` is now `MCPServer`, imported from `mcp.server.mcpserver`.
- Build `pii.py` from Presidio's pattern recognizers, such as `CreditCardRecognizer().analyze(...)`. The default `AnalyzerEngine()` downloads a large language model on first use, which would probably time out inside a hook.

**To decide as a team:**

- The typology `score` and `reason` have no place in `InvestigationResult`, so the compliance officer never sees them. `TxnEvidence` also has no `channel`, which the "Where" section of a SAR needs. I suggest adding all three.
- `SanctionsMatch` does not say whether a match came from the OFAC or the PEP list, and the trial investigation flagged this as missing. I suggest adding a `list_type` field. Agree this before real cases are stored, because old cases without a new required field can no longer be opened.

**What the API expects from Members 2 and 3:**

- `current_user` gets the whole header, such as `Bearer abc`, and raises `NotAuthenticatedError` if the token is missing, wrong or expired. `role` is `investigator` or `compliance_officer`.
- `run_investigation` gives every case a new `case_id` and returns it as `no_findings` or `pending_review`, never already decided. It raises `AccountNotFoundError` for an unknown account and lets `LLMUnavailableError` through. All text in the result is already masked.
- The API refuses a case, with a 500 and nothing saved, if:
  - the draft names a `TXN-...` ID that is not in `evidence`, including transactions mentioned only as background
  - there is evidence but `cited_txn_ids` is empty
  - `no_findings` comes with evidence, sanctions matches or a draft
  - `pending_review` comes without a draft, or without any evidence or sanctions match
  - `find_sensitive` finds unmasked data
- Both exceptions are in `app/contracts.py`.

| API endpoint | Who may call it |
|---|---|
| `GET /healthz` | anyone |
| `POST /api/v1/investigations` with `account_id`, `days` | investigator with access to the account |
| `GET /api/v1/investigations/{case_id}` | the case's investigator, or a compliance officer |
| `POST /api/v1/investigations/{case_id}/decision` with `decision`, `reason` | a compliance officer who did not open the case |
| `POST /api/v1/smoke-test` | any signed-in user |

## 5. Two-day schedule

| When | My work | Gate before moving on |
|---|---|---|
| Day 1, 09:30 | Kickoff: agree sections 2, 3 and 4 | All four members agree |
| Day 1 AM | Task 1: repo, rules, contracts | Contracts merged to `main` |
| Day 1 PM | Task 2: router. Task 3: hooks | Router falls back with Claude switched off |
| Day 1, 18:00 | Merge and smoke test with the team | One SAR draft works end to end |
| Day 2 AM | Task 4: MCP, skills, subagents. Task 5: API | `/investigate-txn ACC-9042` works |
| Day 2, 14:00 | Integration check | All 24 guardrail tests pass |
| Day 2 PM | Task 6: release gate and demo | Zero PII leaks, then go-live |

Every pull request needs passing tests, the guardrail check and one peer review. The team also meets at 14:00 and 18:00 each day.

## 6. Rules for every task

- Python 3.12. `anthropic>=2.21,<3`. LLM calls go only through `app/llm_router.py`.
- Synthetic data only. Keys live in `.env`, which is never committed.
- Nothing files a SAR or freezes an account. `requires_compliance_hitl` is always `True`.
- Every anomaly in a narrative cites its exact `txn_id` and `timestamp`.
- Logs and error messages never contain prompt text or unmasked values.

## 7. Tasks

### Task 1: Repo, rules and contracts

**Files:** create `CLAUDE.md`, `requirements.txt`, `.gitignore`, `.env.example`, `pytest.ini`, `app/contracts.py`, `tests/test_contracts.py`

- [x] Write `tests/test_contracts.py` and see it fail:
  - `test_hitl_cannot_be_disabled`: building `InvestigationResult` with `requires_compliance_hitl=False` raises `ValidationError`.
  - `test_ai_label_cannot_be_removed`: the same for `ai_generated=False`.
  - `test_amount_is_exact`: `TxnEvidence(amount="9800.10")` gives `Decimal("9800.10")`.
  - `test_safety_flags_cannot_be_changed_later`: setting either flag to `False` on an existing result raises `ValidationError`. Added during the build, because the first version allowed it.
  - `test_unknown_fields_are_rejected`: a field outside the contract raises `ValidationError`.
- [x] Write `app/contracts.py` from section 4. Run `pytest tests/test_contracts.py -v` and expect 6 passed.
- [x] Write `CLAUDE.md` with the spec's four rules word for word, followed by section 6.
- [x] Write `.env.example` with no secrets: `ANTHROPIC_API_KEY`, `CLAUDE_MODEL`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`. Put `.env` in `.gitignore`. Model and address settings carry their defaults; the key is blank.
- [ ] Commit, open the pull request, and get all three teammates to approve the contracts.

### Task 2: Claude-to-Ollama router

**Files:** create `app/llm_router.py`, `tests/test_llm_router.py`
**Uses:** `LLMResult` and Member 3's `find_sensitive`. **Provides:** `call_llm`, `UnmaskedDataError`, `LLMUnavailableError`

| Decision | Value |
|---|---|
| Claude timeout and retries | 60 seconds, no retry. A full-length draft may not finish in 30, and retrying a slow call would use up the 3-minute target |
| Claude effort | `output_config={"effort": "low"}`; no `temperature` |
| Ollama timeout | 120 seconds, because the spec's 30 is tight for an 8B model on a laptop |
| Falls back to Ollama on | any Claude API or connection error, a missing key, a refusal, an empty reply, or a reply cut off at the token limit |
| Circuit breaker | opens after 3 failures in a row (429, 5xx, timeout or no connection), skips Claude for 60 seconds, then tries once. Any other reply, such as a refusal, shows Claude is reachable and closes it |
| Ollama context window | 16,384 tokens, because Ollama silently drops the start of a longer prompt. A prompt that might not fit (about 24,000 characters) is refused |
| `fallback_reason` | error class and status code only, such as `RateLimitError:429`, or a fixed word such as `circuit_open` |

- [x] Write the tests with a fake Claude client and a fake Ollama, and see them fail:
  - `test_claude_answers_first`: provider is `claude`.
  - `test_thinking_block_is_skipped`: a reply of thinking then text returns the text.
  - `test_falls_back`, for 429, 500, timeout, 401, refusal and cut-off reply: provider is `ollama_fallback`.
  - `test_breaker_opens_and_recovers`: after 3 failures the fourth call never reaches Claude. After 60 seconds it does.
  - `test_unmasked_prompt_is_refused`: a prompt containing `4111 1111 1111 1111` raises `UnmaskedDataError`, and neither provider is called.
  - `test_reason_has_no_prompt_text`: an error that echoes the prompt does not reach `fallback_reason`.
  - `test_both_down`: raises `LLMUnavailableError`.
  - `test_missing_key_falls_back` and `test_missing_masking_code_refuses_everything`: added during the build.
- [x] Write `app/llm_router.py`. Run `pytest tests/test_llm_router.py -v` and expect all passed.
- [ ] Live check: one call with a real key, then one with Claude's address set to an unreachable host. Record both providers in section 9.
- [x] Commit.

### Task 3: Masking and audit hooks

**Files:** create `scripts/run_hook.sh`, `scripts/mask_pci_pii.py`, `scripts/audit_hook.py`, `.claude/settings.hooks-off.json`, `tests/test_hooks.py`
**Uses:** Member 3's `mask_text` and `find_sensitive`

| Event | What the hook does |
|---|---|
| `UserPromptSubmit` | Blocks a prompt with sensitive data. Claude Code cannot rewrite a prompt here |
| `PreToolUse`, all tools | Blocks a tool call containing sensitive data, except `Write` and `Edit` under `data/` and `tests/`, where the fake card numbers live |
| `PostToolUse`, all tools | Returns `updatedToolOutput` with every string masked and the result's structure unchanged |
| `PostToolUse` and `PostToolUseFailure`, all tools | `audit_hook.py` appends time, session, tool and status to `logs/audit.jsonl`, with no content |

**When a hook breaks:** `run_hook.sh` turns any crash or missing Python into a block. `"onFailure": "block"` also covers timeouts, but only on Claude Code 2.1.295 or later, so everyone should update. If masking fails after a tool has run, or takes over 20 seconds, the hook hides the whole result.

**`@file` mentions skip the hooks,** so the settings deny reading `data/*.csv` and `.env` directly. Use the ledger MCP server to look at ledger data.

**Switching the hooks on:** they are off, because without Member 3's `pii.py` they block everything. Once it is merged, run this, then restart Claude Code:

```bash
git mv .claude/settings.hooks-off.json .claude/settings.json
```

- [x] Write tests that run the scripts with JSON on standard input, and see them fail:
  - `test_prompt_with_card_is_blocked`: exit code 2, and the card number is not in the error text.
  - `test_clean_prompt_passes`: exit code 0.
  - `test_tool_output_is_masked`: a nested result has no card number and keeps the same keys.
  - `test_seed_data_write_is_allowed`: a `Write` to `data/aml_transactions.csv` passes.
  - `test_path_escape_is_blocked`: a `Write` to `data/../app/x.py` containing a card number is blocked.
  - `test_bad_json_blocks`: exit code 2.
  - Added during the build: missing Python, a broken script and missing masking code all block, and the audit log has no content.
- [x] Write the scripts and settings. Run `pytest tests/test_hooks.py -v` and expect all passed.
- [x] In Claude Code, with a stand-in masker, confirm that a card number is blocked in a prompt and masked in a tool result. Commit.
- [ ] After `pii.py` is merged: switch the hooks on and repeat that check with the real masker.

### Task 4: MCP servers, skills, subagents and command

**Files:** create `.mcp.json`, `.claude/skills/aml-typology-check/SKILL.md`, `.claude/skills/sar-narrative-drafter/SKILL.md`, three files in `.claude/agents/`, `.claude/commands/investigate-txn.md`, `tests/test_claude_config.py`

| Item | What it does | Tools allowed |
|---|---|---|
| MCP `ledger_db` | Member 3's read-only DuckDB server | – |
| MCP `aml_policies` | `@modelcontextprotocol/server-filesystem@2.4.3` on `./data/aml_rules` | – |
| Skill `aml-typology-check` | Runs the ledger checks and explains the scores. Never calculates them itself | – |
| Skill `sar-narrative-drafter` | Writes Who, What, When, Where, Why, with a `txn_id` and time on every claim | – |
| `TxnAnalyzerAgent` | Finds velocity and structuring patterns | `get_transactions`, `run_typology_checks` |
| `SanctionsScreenAgent` | Scores names against the sanctions list | `screen_counterparties` |
| `SARDrafterAgent` | Writes the draft from verified evidence | policy file reading only |
| `/investigate-txn` | Runs the three agents in order and shows the brief for human review | – |

Windows teammates set `AML_PYTHON=.venv/Scripts/python.exe`, because `.mcp.json` points at the macOS and Linux path. The policy server asks for Node 24; on Node 22 it works with a warning.

- [x] Write `tests/test_claude_config.py` and see it fail:
  - `test_agents_have_exactly_the_planned_tools`: no agent can write files, run commands or use another agent's tools.
  - `test_mcp_versions_pinned`: every `npx` package has an exact version.
  - `test_policy_server_cannot_write`: its write tools are denied in the settings. This takes effect when the Task 3 settings are switched on.
  - `test_no_dollar_amounts`: in commands and skills, Claude Code would read `$9,800` as "argument 9".
- [x] Write the files. Run `pytest tests/test_claude_config.py -v` and expect 8 passed.
- [x] Try the command in Claude Code with a stand-in ledger server, on a structuring account, an ordinary account and a ledger that fails to start.
- [ ] With the real ledger, run `/investigate-txn ACC-9042`. Expect all four $9,800 deposits cited, and no cited ID missing from the ledger.
- [ ] Run it on an ordinary account. Expect "no suspicious pattern" and no SAR draft. Commit.

### Task 5: API and human approval

**Files:** create `app/main.py`, `app/case_store.py`, `tests/test_api.py`
**Uses:** `run_investigation`, `current_user`, and the contracts

Cases are kept in a small SQLite file, `var/cases.db`, so a decision survives a restart. `CASE_DB_PATH` moves it. Git ignores the folder.

- [x] Write the tests with fake versions of Member 2's and Member 3's functions, and see them fail:
  - `test_no_token_is_401`.
  - `test_other_account_is_403`: an investigator without access to the account.
  - `test_unknown_account_is_404`.
  - `test_investigator_cannot_approve`: 403.
  - `test_cannot_approve_own_case`: 403, even with the compliance role.
  - `test_decision_needs_reason`: an empty reason gives 422, for approvals as well as rejections.
  - `test_second_decision_is_409`: a decided case cannot be changed.
  - `test_both_models_down_is_503`: the message is plain and contains no case data.
  - Added during the build: two officers deciding at once have one winner, an investigator gets the same 404 for someone else's case as for a missing one, agents cannot return a decided case, and validation errors do not repeat the input.
- [x] Write `app/main.py` with the five endpoints. Run `pytest tests/test_api.py -v` and expect all passed.
- [x] Run the live server with stand-ins, including a restart between opening and deciding a case.
- [ ] Replace the fakes with the merged code and run one case through Member 4's screen. Commit.

### Task 6: Release gate and demo

- [ ] Run `pytest tests/test_guardrails_24.py tests/test_eval_gate.py -v`. Any failure stops the release.
- [ ] Time one full investigation of `ACC-9042`. It must be under 3 minutes.
- [ ] Turn Claude off and repeat. The screen must show that Ollama answered.
- [ ] Member 4 starts the production stack. Check `/healthz` and `/api/v1/smoke-test`.
- [ ] Rehearse the demo:
  1. Investigate `ACC-9042` and show the four deposits.
  2. Show a masked card number.
  3. Try to approve as the investigator, and get refused.
  4. Approve as the Compliance Officer.
  5. Switch Claude off and run again.

## 8. Risks

| Risk | What I do about it |
|---|---|
| A teammate's code arrives late | Build against the section 4 contracts with fakes, and swap at 14:00 |
| Masking is not ready on Day 1 | Hooks and router refuse everything until it is, so ask Member 3 to deliver `pii.py` first |
| A failed command can show Claude unmasked data, because Claude Code does not let hooks change error output | Use synthetic data only, and have the MCP server mask its errors too |
| Ollama is too slow on a laptop | Download `llama3.1:8b` (about 5 GB) before Day 1 and time it |
| Docker is missing on my Mac | Member 4 tests containers, or I install Docker Desktop before Day 2 |
| The trainer insists on the old model | Change `CLAUDE_MODEL`. Amazon Bedrock still serves it, but that needs a different client |

## 9. Execution log

Fill this in as each task finishes. Evidence means a test result, a commit or a screenshot.

| Task | Planned | Status | Finished | Commit or PR | Evidence |
|---|---|---|---|---|---|
| 1. Repo, rules, contracts | Day 1 AM | Built, awaiting team approval | | Branch `feat/api-core` | 6 contract tests pass (15 Dec 2026) |
| 2. Router | Day 1 PM | Built, live check pending | | Branch `feat/api-core` | 29 router tests pass (15 Dec 2026). Live check needs an API key and `llama3.1:8b` |
| 3. Hooks | Day 1 PM | Built, switched off until `pii.py` is merged | | Branch `feat/api-core` | 27 hook tests pass. Checked in Claude Code 2.1.212 and 2.1.345 with a stand-in masker (15 Dec 2026) |
| 4. MCP, skills, subagents | Day 2 AM | Built, real ledger run pending | | Branch `feat/api-core` | 8 config tests pass. Trial runs with a stand-in ledger: 4 of 4 deposits cited, no invented IDs, no SAR for the ordinary account (15 Dec 2026) |
| 5. API and approval | Day 2 AM | Built, waiting for Members 2, 3 and 4 | | Branch `feat/api-core` | 41 API tests pass. Live server run with stand-ins (15 Dec 2026) |
| Review of tasks 1 to 5 | | Done | 15 Dec 2026 | Branch `feat/api-core` | Independent review: 12 important findings, all fixed or written into section 4. 157 tests pass. Trial repeated with hooks on, in both Claude Code versions |
| 6. Release gate and demo | Day 2 PM | Not started | | | |

### Known small issues

Found in the review and left for later:

- Blocked prompts and tool calls are not in the audit log.
- If card numbers are used as field names, masking can merge two of them, or leave one visible when the result is hidden.
- Timestamps without a time zone are accepted. Ledger data should use UTC.
- `.env` is loaded only by the API. A script that calls `call_llm` directly must call `load_dotenv()` first, including the Task 2 live check.

## 10. Done means

- [ ] All six tasks are merged to `main` with a peer review.
- [ ] The three targets in section 1 are measured, with results in section 9.
- [ ] All 24 guardrail tests pass, with zero PII leaks in the red-team run.
- [ ] The team has rehearsed the demo once, including the Ollama fallback.
