---
name: sar-narrative-drafter
description: Draft a Suspicious Activity Report narrative as Who, What, When, Where and Why, citing the exact transaction ID and time for every claim. Use when verified AML evidence is ready to be written up for a Compliance Officer.
---

# SAR narrative drafter

Write only from the evidence you were given. A Compliance Officer reads this draft and decides; nothing is filed automatically.

1. Read the writing rules: call `read_text_file` with the path `sar_guidelines.md`, with no folder in front.
2. Draft the five sections.
3. Check every transaction ID, time, amount and name against the evidence, then fix or remove anything that does not match.

| Section | Answers |
|---|---|
| `who` | The account and the counterparties involved |
| `what` | The pattern, with the amount of each transaction |
| `when` | The period, and the time of each transaction |
| `where` | The channels, branches or countries, if the evidence gives them. Otherwise "Not stated in the evidence" |
| `why` | Why this is suspicious, and any innocent explanation that was raised |

## Rules

- Put the `txn_id` and `timestamp` in brackets after every claim about a transaction, like this: `[TXN-0001, 2026-12-01T09:30:00Z]`.
- Give a total only if you add up the listed amounts and show the IDs it covers.
- Leave masked values such as `<CREDIT_CARD>` exactly as they are.
- Say activity is "consistent with" a pattern. Never state that someone committed a crime.
- A sanctions match is a possible match. Give its score and say that it needs checking.

## Output

Return one JSON object and nothing else, with the fields `who`, `what`, `when`, `where`, `why` (text) and `cited_txn_ids` (a list of every ID used).

If the only finding is a possible sanctions match, draft from that, say that no transaction was flagged, and leave `cited_txn_ids` empty.

If there are no transactions and no sanctions matches, return `null`.
