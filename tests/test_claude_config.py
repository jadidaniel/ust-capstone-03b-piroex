"""Checks on the Claude Code setup: MCP servers, skills, subagents and the command."""

import json
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).parents[1]
CLAUDE = REPO / ".claude"
LEDGER = "mcp__ledger_db__"
POLICY = "mcp__aml_policies__"


def parse(path: Path) -> tuple[dict, str]:
    _, frontmatter, body = path.read_text().split("---\n", 2)
    return yaml.safe_load(frontmatter), body


def agents() -> dict[str, dict]:
    parsed = [parse(path)[0] for path in (CLAUDE / "agents").glob("*.md")]
    return {agent["name"]: agent for agent in parsed}


def tools_of(agent: dict) -> set[str]:
    return {tool.strip() for tool in agent["tools"].split(",")}


def servers() -> dict[str, dict]:
    return json.loads((REPO / ".mcp.json").read_text())["mcpServers"]


def test_agents_have_exactly_the_planned_tools():
    # Leaving out "tools" would give an agent every tool.
    assert {name: tools_of(agent) for name, agent in agents().items()} == {
        "TxnAnalyzerAgent": {f"{LEDGER}get_transactions", f"{LEDGER}run_typology_checks"},
        "SanctionsScreenAgent": {f"{LEDGER}screen_counterparties"},
        "SARDrafterAgent": {f"{POLICY}read_text_file"},
    }


def test_agent_skills_exist():
    used = {skill for agent in agents().values() for skill in agent.get("skills", [])}
    assert used == {"aml-typology-check", "sar-narrative-drafter"}
    for skill in used:
        frontmatter, _ = parse(CLAUDE / "skills" / skill / "SKILL.md")
        assert frontmatter["name"] == skill
        assert frontmatter["description"]


def test_mcp_versions_pinned():
    assert set(servers()) == {"ledger_db", "aml_policies"}
    for server in servers().values():
        if server["command"] == "npx":
            package = next(arg for arg in server["args"] if arg.startswith("@"))
            assert re.fullmatch(r"@[\w-]+/[\w-]+@\d+\.\d+\.\d+", package)


def test_policy_server_sees_only_the_rules_folder():
    assert servers()["aml_policies"]["args"][-1].endswith("/data/aml_rules")


def test_policy_server_ignores_wider_access():
    # Without --confine-roots, a client can swap the rules folder for the whole project.
    assert {"--read-only", "--confine-roots"} <= set(servers()["aml_policies"]["args"])


def test_ledger_server_can_import_the_project():
    assert servers()["ledger_db"]["env"]["PYTHONPATH"] == "${CLAUDE_PROJECT_DIR:-.}"


def test_no_transactions_is_not_a_clean_result():
    skill = (CLAUDE / "skills/aml-typology-check/SKILL.md").read_text()
    command = (CLAUDE / "commands/investigate-txn.md").read_text()
    assert "No transactions found" in skill
    assert "No transactions found" in command


def test_shell_scripts_keep_unix_line_endings():
    assert "*.sh text eol=lf" in (REPO / ".gitattributes").read_text()


def test_policy_server_cannot_write():
    live = CLAUDE / "settings.json"
    settings = live if live.exists() else CLAUDE / "settings.hooks-off.json"
    denied = set(json.loads(settings.read_text())["permissions"]["deny"])
    for tool in ("write", "append", "edit", "move", "copy"):
        assert f"{POLICY}{tool}_file" in denied
    assert f"{POLICY}create_directory" in denied


def test_command_is_run_by_people_only():
    frontmatter, body = parse(CLAUDE / "commands/investigate-txn.md")
    assert frontmatter["disable-model-invocation"] is True
    assert "$ARGUMENTS" in body
    for agent in agents():
        assert agent in body


@pytest.mark.parametrize("folder", ["commands", "skills"])
def test_no_dollar_amounts(folder):
    # Claude Code replaces "$9" with the ninth argument, so "$9,800" would be garbled.
    files = list((CLAUDE / folder).rglob("*.md"))
    assert files
    for path in files:
        assert not re.search(r"\$\d", path.read_text()), path
