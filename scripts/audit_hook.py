"""Claude Code hook that records each tool call in logs/audit.jsonl, without its content."""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

LOG = Path(__file__).resolve().parents[1] / "logs" / "audit.jsonl"

event = json.load(sys.stdin.buffer)
entry = {
    "time": datetime.now(UTC).isoformat(),
    "session": event["session_id"],
    "tool": event["tool_name"],
    "status": "error" if event["hook_event_name"] == "PostToolUseFailure" else "ok",
}
LOG.parent.mkdir(exist_ok=True)
with LOG.open("a", encoding="utf-8") as log:
    log.write(json.dumps(entry) + "\n")
