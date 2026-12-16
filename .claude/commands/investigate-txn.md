---
description: Run a full AML/KYC investigation on one account and show a SAR brief for human review
argument-hint: "[account ID] [days, default 30]"
disable-model-invocation: true
---

Run a full AML/KYC investigation on account $ARGUMENTS and output a SAR brief for human review.

The first value is the account ID, such as `ACC-9042`. The second, if given, is the number of days; otherwise use 30. If there is no account ID, ask for one and stop.

1. Run **TxnAnalyzerAgent** and **SanctionsScreenAgent** at the same time, with the account ID and days.
2. If either one failed, report that and stop. An unfinished check is not a clean result.
   If TxnAnalyzerAgent found no transactions at all, say "No transactions found for this account and period. Check the account ID." and stop.
3. If there are no findings and no sanctions matches, say "No suspicious pattern found" with the period checked, and stop. Do not draft a SAR.
4. Otherwise run **SARDrafterAgent**. Give it the full findings and matches, with every `txn_id`, `timestamp`, amount, currency, counterparty and channel.
5. Compare every ID, time and amount in the draft with the findings. If anything does not match, send the draft back once with the mismatch. If it still does not match, show the mismatch instead of the draft.

Show the brief in this order:

- **Status:** `AI-GENERATED DRAFT. requires_compliance_hitl = True`
- **Findings:** typology, score and reason
- **Evidence:** a table of `txn_id`, `timestamp`, amount, currency and counterparty
- **Sanctions:** possible matches and scores, or "No sanctions matches"
- **SAR draft:** Who, What, When, Where, Why, word for word as the drafter wrote them. Never shorten them: every claim must keep its `[txn_id, timestamp]`
- **Next step:** a Compliance Officer who did not open this case must approve or reject it

Never file a SAR, freeze an account, or say that either has been done.
