"""Rewrite only explicitly approved, simple Codex Bash invocations."""

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys


ALLOWLIST = Path(__file__).with_name("rtk-allowlist.json")
SIMPLE_COMMAND = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?: [A-Za-z0-9_./:=,+%@-]+)*")


PR_CHECKS = re.compile(r"gh pr checks [1-9][0-9]*")
RG_DIRECTORY = re.compile(r"rg --files ([A-Za-z0-9_./:=,+%@][A-Za-z0-9_./:=,+%@-]*)")


def is_approved(command, approved, cwd):
    if command in approved:
        return True
    if "gh pr checks <number>" in approved and PR_CHECKS.fullmatch(command):
        return True
    if "rg --files <directory>" not in approved:
        return False

    match = RG_DIRECTORY.fullmatch(command)
    if not match:
        return False
    directory = Path(match.group(1))
    if directory.is_absolute():
        return directory.is_dir()
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return False
    return (Path(cwd) / directory).is_dir()


def main():
    event = json.load(sys.stdin)
    if not isinstance(event, dict) or (
        event.get("hook_event_name") != "PreToolUse" or event.get("tool_name") != "Bash"
    ):
        return
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict):
        return
    command = tool_input.get("command")
    if not isinstance(command, str) or not SIMPLE_COMMAND.fullmatch(command):
        return

    approved = json.loads(ALLOWLIST.read_text(encoding="utf-8"))
    if not isinstance(approved, list):
        return

    binary = sys.argv[1]
    custom = next((entry for entry in approved
                   if isinstance(entry, dict) and entry.get("command") == command), None)
    if custom is not None:
        executable = custom.get("executable")
        if not isinstance(executable, str):
            return
        target = Path(executable)
        program, *args = command.split()
        if (not target.is_absolute() or target.name != program or not target.is_file()
                or not os.access(target, os.X_OK) or not os.access(binary, os.X_OK)):
            return
        # The absolute tool path selects RTK's TOML filter dispatcher, even if it
        # has a built-in handler for this tool. RTK enforces filter trust itself.
        rewritten = [executable, *args]
    else:
        if not is_approved(command, approved, event.get("cwd")):
            return
        result = subprocess.run(
            [binary, "hook", "check", "--agent", "codex", "--", command],
            capture_output=True,
            text=True,
            timeout=1,
        )
        replacement = result.stdout.rstrip("\n")
        prefix = "rtk "
        if (result.returncode or not replacement.startswith(prefix)
                or not SIMPLE_COMMAND.fullmatch(replacement)):
            return
        rewritten = replacement.removeprefix(prefix).split()

    tool_input["command"] = shlex.join([binary, *rewritten])
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "updatedInput": tool_input,
    }}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
