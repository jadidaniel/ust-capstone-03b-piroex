"""Claude Code hook that keeps card numbers and personal IDs away from the model.

Blocks prompts and tool calls that contain sensitive data, and masks tool results.
Run through run_hook.sh, which turns any crash here into a block.
"""

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Synthetic card numbers have to be written somewhere: only these folders.
SEED_FOLDERS = (ROOT / "data", ROOT / "tests")
WITHHELD = "[withheld: masking failed]"
SHORTEST_NUMERIC_ID = 12  # digits; Aadhaar


def main() -> None:
    event = json.load(sys.stdin)
    handlers = {
        "UserPromptSubmit": check_prompt,
        "PreToolUse": check_tool_call,
        "PostToolUse": mask_tool_output,
    }
    handlers[event["hook_event_name"]](event)


def check_prompt(event: dict) -> None:
    if found := find_in(event["prompt"]):
        hide_prompt = {"hookEventName": "UserPromptSubmit", "suppressOriginalPrompt": True}
        print(json.dumps({"hookSpecificOutput": hide_prompt}))
        block(f"your prompt contains {found}. Mask it and try again.")


def check_tool_call(event: dict) -> None:
    found = find_in(event["tool_input"])
    if found and not is_seed_data_write(event):
        block(f"this {event['tool_name']} call contains {found}.")


def mask_tool_output(event: dict) -> None:
    original = event["tool_response"]
    try:
        from app.guardrails.pii import find_sensitive, mask_text

        def mask_number(number: int) -> int:
            text = str(number)
            return 0 if len(text) >= SHORTEST_NUMERIC_ID and find_sensitive(text) else number

        safe = transform(original, mask_text, mask_number)
    except Exception:
        # A failure here cannot block: the tool already ran. Hide the result instead.
        safe = transform(original, lambda _: WITHHELD, lambda _: 0, keep_keys=True)
    if safe != original:
        output = {"hookEventName": "PostToolUse", "updatedToolOutput": safe}
        print(json.dumps({"hookSpecificOutput": output}))


def transform(
    value: Any,
    on_text: Callable[[str], str],
    on_number: Callable[[int], int],
    keep_keys: bool = False,
) -> Any:
    """Apply the functions to every string and number, keeping the structure unchanged."""
    if isinstance(value, str):
        return on_text(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return on_number(value)
    if isinstance(value, list):
        return [transform(item, on_text, on_number, keep_keys) for item in value]
    if isinstance(value, dict):
        return {
            key if keep_keys else on_text(key): transform(item, on_text, on_number, keep_keys)
            for key, item in value.items()
        }
    return value


def find_in(value: Any) -> str:
    """Return the kinds of sensitive data in the value, never the data itself."""
    from app.guardrails.pii import find_sensitive

    found: set[str] = set()

    def collect(text: str) -> str:
        found.update(find_sensitive(text))
        return text

    def collect_number(number: int) -> int:
        if len(str(number)) >= SHORTEST_NUMERIC_ID:
            collect(str(number))
        return number

    transform(value, collect, collect_number)
    return ", ".join(sorted(found))


def is_seed_data_write(event: dict) -> bool:
    if event["tool_name"] not in ("Write", "Edit"):
        return False
    path = Path(event["tool_input"]["file_path"]).resolve()
    return any(path.is_relative_to(folder) for folder in SEED_FOLDERS)


def block(reason: str) -> None:
    print(f"Blocked: {reason}", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
