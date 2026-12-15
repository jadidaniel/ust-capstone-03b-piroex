---
name: aml-typology-check
description: Check an account's transactions for structuring (smurfing), rapid velocity, mule and round-trip patterns, and explain the scores. Use when asked to analyze an account or a batch of transactions for money laundering.
---

# AML typology check

The ledger's fixed rules find and score the patterns. Your job is to run them and explain what they found. Never calculate or adjust a score yourself.

1. Call `run_typology_checks` with the account ID and number of days. Use 30 days if none is given.
2. Call `get_transactions` for the same period to see the surrounding activity.
3. Say how many transactions the period contains. If there are none, say "No transactions found for this account and period" and stop: the account ID may be wrong, so this is not a clean result.
4. Report each finding using the table and rules below.

| Typology | What it looks like |
|---|---|
| `structuring` | Repeated deposits kept just under a reporting threshold (10,000 USD, or 50,000 INR) |
| `velocity` | Unusually many transactions, or unusually large totals, in a short time |
| `mule` | Money arrives from several sources and leaves again quickly |
| `round_trip` | Money leaves and comes back to the same account through others |

## For each finding, report

- The typology, the score exactly as returned, and the reason in plain words.
- Every transaction in its evidence: `txn_id`, `timestamp`, amount, currency, counterparty and channel, copied exactly.
- Any innocent explanation the surrounding transactions support.

If there are transactions but the checks return nothing, say "No suspicious pattern found" and stop. Do not go looking for patterns of your own.

If a tool fails, say which one and stop. Never fill the gap with a guess.
