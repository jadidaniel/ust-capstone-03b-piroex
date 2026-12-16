"""Claude Code hook that keeps card numbers and personal IDs away from the model.

Blocks prompts and tool calls that contain sensitive data, and masks tool results.
Any failure blocks the action or hides the result. Messages name the error, never the data.
"""

import json
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Synthetic card numbers have to be written somewhere: only these folders.
SEED_FOLDERS = (ROOT / "data", ROOT / "tests")
WITHHELD = "[withheld: masking failed]"
SHORTEST_NUMERIC_ID = 9  # digits; SSN
MASKING_SECONDS = 20  # must stay below the hook timeout in the settings


def main() -> None:
    # Read bytes: Windows would otherwise decode the text as cp1252.
    event = json.load(sys.stdin.buffer)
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

        def mask_number(number: float) -> float:
            digits = digits_of(number)
            return 0 if digits and find_sensitive(digits) else number

        safe = within_deadline(lambda: transform(original, mask_text, mask_number))
    except Exception:
        # A failure here cannot block: the tool already ran. Hide the result instead.
        safe = transform(original, lambda _: WITHHELD, lambda _: 0, keep_keys=True)
    if safe != original:
        output = {"hookEventName": "PostToolUse", "updatedToolOutput": safe}
        print(json.dumps({"hookSpecificOutput": output}))


def transform(
    value: Any,
    on_text: Callable[[str], str],
    on_number: Callable[[float], float],
    keep_keys: bool = False,
) -> Any:
    """Apply the functions to every string and number, keeping the structure unchanged."""
    if isinstance(value, str):
        return on_text(value)
    if isinstance(value, int | float) and not isinstance(value, bool):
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

    def collect_number(number: float) -> float:
        collect(digits_of(number))
        return number

    within_deadline(lambda: transform(value, collect, collect_number))
    return ", ".join(sorted(found))


def digits_of(number: float) -> str:
    """Return a whole number's digits if there are enough of them to be an ID, or ""."""
    digits = str(int(number)) if number == number // 1 else ""
    return digits if len(digits) >= SHORTEST_NUMERIC_ID else ""


def within_deadline(work: Callable[[], Any]) -> Any:
    """Run the work, or raise TimeoutError before Claude Code gives up on this hook."""
    result: list[Any] = []
    errors: list[Exception] = []

    def run() -> None:
        try:
            result.append(work())
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(MASKING_SECONDS)
    if errors:
        raise errors[0]
    if not result:
        raise TimeoutError
    return result[0]


def is_seed_data_write(event: dict) -> bool:
    if event["tool_name"] not in ("Write", "Edit"):
        return False
    path = Path(event["tool_input"]["file_path"]).resolve()
    return any(path.is_relative_to(folder) for folder in SEED_FOLDERS)


def block(reason: str) -> None:
    print(f"Blocked: {reason}", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Claude Code shows this to the model, so leave out the message and traceback.
        block(f"the masking hook failed ({type(error).__name__}).")
