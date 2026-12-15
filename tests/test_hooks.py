"""Hook tests: run the real scripts the way Claude Code does, in a copy of the project."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).parents[1]
CARD = "4111 1111 1111 1111"
# Stand-in for Member 3's app/guardrails/pii.py
FAKE_PII = f"""
def find_sensitive(text):
    return ["CREDIT_CARD"] if {CARD!r} in text or "4111111111111111" in text else []

def mask_text(text):
    return text.replace({CARD!r}, "<CREDIT_CARD>")
"""


@pytest.fixture
def project(tmp_path):
    shutil.copytree(REPO / "scripts", tmp_path / "scripts")
    (tmp_path / "app/guardrails").mkdir(parents=True)
    (tmp_path / "app/guardrails/pii.py").write_text(FAKE_PII)
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/python").symlink_to(sys.executable)
    return tmp_path


def run_hook(project, script, payload):
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        ["sh", str(project / "scripts/run_hook.sh"), script],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=30,
    )


def mask(project, payload):
    return run_hook(project, "mask_pci_pii.py", payload)


def prompt(text):
    return {"hook_event_name": "UserPromptSubmit", "prompt": text}


def before(tool, **tool_input):
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}


def after(response):
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {},
        "tool_response": response,
    }


def new_output(result):
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["hookSpecificOutput"]["updatedToolOutput"]


def test_prompt_with_card_is_blocked(project):
    result = mask(project, prompt(f"check {CARD}"))
    assert result.returncode == 2
    assert "CREDIT_CARD" in result.stderr
    assert CARD not in result.stdout + result.stderr
    assert json.loads(result.stdout)["hookSpecificOutput"]["suppressOriginalPrompt"] is True


def test_clean_prompt_passes(project):
    result = mask(project, prompt("investigate ACC-9042"))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_tool_call_with_card_is_blocked(project):
    result = mask(project, before("Bash", command="lookup", options={"args": [CARD]}))
    assert result.returncode == 2
    assert CARD not in result.stdout + result.stderr


def test_clean_tool_call_passes(project):
    assert mask(project, before("Bash", command="ls")).returncode == 0


@pytest.mark.parametrize("path", ["data/aml_transactions.csv", "tests/test_pii.py"])
def test_seed_data_write_is_allowed(project, path):
    payload = before("Write", file_path=str(project / path), content=CARD)
    assert mask(project, payload).returncode == 0


@pytest.mark.parametrize("path", ["data/../app/x.py", "app/data/x.py", "../data/x.csv"])
def test_path_escape_is_blocked(project, path):
    payload = before("Write", file_path=f"{project}/{path}", content=CARD)
    assert mask(project, payload).returncode == 2


def test_only_write_tools_get_the_seed_data_exception(project):
    payload = before("Bash", file_path=str(project / "data/x.csv"), command=CARD)
    assert mask(project, payload).returncode == 2


def test_tool_output_is_masked(project):
    response = {"stdout": f"paid by {CARD}", "rows": [{"n": 4111111111111111}], "ok": True}
    assert new_output(mask(project, after(response))) == {
        "stdout": "paid by <CREDIT_CARD>",
        "rows": [{"n": 0}],
        "ok": True,
    }


def test_mcp_text_output_is_masked(project):
    assert new_output(mask(project, after([{"type": "text", "text": CARD}]))) == [
        {"type": "text", "text": "<CREDIT_CARD>"}
    ]


def test_clean_output_is_left_alone(project):
    result = mask(project, after({"stdout": "fine", "interrupted": False}))
    assert (result.returncode, result.stdout) == (0, "")


@pytest.mark.parametrize("break_masking", ["missing", "crashing"])
def test_output_is_withheld_when_masking_fails(project, break_masking):
    pii = project / "app/guardrails/pii.py"
    if break_masking == "missing":
        pii.unlink()
    else:
        pii.write_text("def find_sensitive(t): 1/0\ndef mask_text(t): 1/0\n")
    output = new_output(mask(project, after({"stdout": CARD, "isImage": False})))
    assert output == {"stdout": "[withheld: masking failed]", "isImage": False}


@pytest.mark.parametrize("payload", [prompt("hello"), before("Bash", command="ls")])
def test_missing_masking_code_blocks(project, payload):
    (project / "app/guardrails/pii.py").unlink()
    assert mask(project, payload).returncode == 2


@pytest.mark.parametrize("payload", ["not json", "[]", "{}", '{"hook_event_name": "Other"}'])
def test_bad_json_blocks(project, payload):
    assert mask(project, payload).returncode == 2


def test_missing_python_blocks(project):
    (project / ".venv/bin/python").unlink()
    result = mask(project, prompt("hello"))
    assert result.returncode == 2
    assert "CLAUDE.md" in result.stderr


def test_broken_script_blocks(project):
    (project / "scripts/mask_pci_pii.py").write_text("syntax error here")
    assert mask(project, prompt("hello")).returncode == 2


@pytest.mark.parametrize(
    ("event", "status"), [("PostToolUse", "ok"), ("PostToolUseFailure", "error")]
)
def test_audit_has_no_content(project, event, status):
    payload = {
        "hook_event_name": event,
        "session_id": "s1",
        "tool_name": "Bash",
        "tool_input": {"command": CARD},
        "tool_response": CARD,
        "error": CARD,
    }
    for _ in range(2):
        assert run_hook(project, "audit_hook.py", payload).returncode == 0
    lines = (project / "logs/audit.jsonl").read_text().splitlines()
    assert len(lines) == 2
    entry = json.loads(lines[0])
    assert entry.pop("time")
    assert entry == {"session": "s1", "tool": "Bash", "status": status}


def load_settings():
    live = REPO / ".claude/settings.json"
    return json.loads((live if live.exists() else REPO / ".claude/settings.hooks-off.json").read_text())


def test_settings_wire_up_every_hook():
    hooks = load_settings()["hooks"]
    commands = {
        event: [hook["command"].split()[-1] for group in groups for hook in group["hooks"]]
        for event, groups in hooks.items()
    }
    assert commands == {
        "UserPromptSubmit": ["mask_pci_pii.py"],
        "PreToolUse": ["mask_pci_pii.py"],
        "PostToolUse": ["mask_pci_pii.py", "audit_hook.py"],
        "PostToolUseFailure": ["audit_hook.py"],
    }
    for event in ("UserPromptSubmit", "PreToolUse"):
        assert hooks[event][0]["hooks"][0]["onFailure"] == "block"


def test_ledger_and_secrets_cannot_be_read_directly():
    # @file mentions skip the hooks, so these files are denied outright.
    assert set(load_settings()["permissions"]["deny"]) >= {"Read(/data/*.csv)", "Read(.env)"}
