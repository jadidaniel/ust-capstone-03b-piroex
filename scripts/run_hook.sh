#!/bin/sh
# Runs a hook script with the project's Python (macOS, Linux, or Git Bash on Windows).
# Any failure becomes exit code 2, the only code that makes Claude Code block the action.
root=$(cd "$(dirname "$0")/.." && pwd) || exit 2

python="$root/.venv/bin/python"
[ -x "$python" ] || python="$root/.venv/Scripts/python.exe"
if [ ! -x "$python" ]; then
    echo "Blocked: the project's Python environment is missing. See Setup in CLAUDE.md." >&2
    exit 2
fi

"$python" "$root/scripts/$1" || exit 2
