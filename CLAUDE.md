# CLAUDE.md — FinServ AML/KYC Investigator

- Strictly mask all PANs, IBANs, SSNs, and Aadhaar numbers before any prompt leaves the service.
- NEVER auto-file a SAR or freeze a bank account; always return `requires_compliance_hitl = True`.
- Cite exact `txn_id` and `timestamp` for every anomaly in SAR narratives.
- Comply with RBI FREE-AI & PCI-DSS data minimization rules.

## Rules for every change

- Python 3.12. LLM calls go only through `app/llm_router.py` (Claude first, Ollama as fallback).
- Synthetic data only. Keys live in `.env`, which is never committed.
- Logs and error messages never contain prompt text or unmasked values.
- `app/contracts.py` is shared by the whole team. Change it only in a pull request all four members approve.
- Stay inside the files your role owns. The ownership table is in `docs/Member1_Tech_Lead_Plan.md`, section 2.
- Run `.venv/bin/pytest` before every commit. Every pull request needs passing tests and one peer review.

## Setup

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # then add your own key
.venv/bin/pytest
```
