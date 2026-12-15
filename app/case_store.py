"""Keeps investigation cases in a local SQLite file, so decisions survive a restart."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.contracts import Decision, InvestigationResult

PROJECT = Path(__file__).resolve().parents[1]


def save(case: InvestigationResult) -> None:
    """Store a new case. Raises sqlite3.IntegrityError if the case ID already exists."""
    with _connect() as db:
        db.execute(
            "INSERT INTO cases (case_id, status, body) VALUES (?, ?, ?)",
            (case.case_id, case.status, case.model_dump_json()),
        )


def load(case_id: str) -> InvestigationResult | None:
    with _connect() as db:
        row = db.execute("SELECT body FROM cases WHERE case_id = ?", (case_id,)).fetchone()
    return InvestigationResult.model_validate_json(row[0]) if row else None


def record_decision(case: InvestigationResult, decision: Decision) -> InvestigationResult | None:
    """Save the decision, or return None if the case is no longer waiting for one."""
    decided = case.model_copy(deep=True)
    decided.status = decision.decision
    decided.decision = decision
    with _connect() as db:
        # The status check and the update are one step, so only one decision can win.
        changed = db.execute(
            "UPDATE cases SET status = ?, body = ? WHERE case_id = ? AND status = 'pending_review'",
            (decided.status, decided.model_dump_json(), case.case_id),
        ).rowcount
    return decided if changed else None


def database_path() -> Path:
    return Path(os.getenv("CASE_DB_PATH") or PROJECT / "var/cases.db")


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    try:
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS cases"
                " (case_id TEXT PRIMARY KEY, status TEXT NOT NULL, body TEXT NOT NULL)"
            )
            yield db
    finally:
        db.close()
