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


PLACEHOLDERS = {
    "<number>": re.compile(r"[1-9][0-9]*"),
    "<word>": re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*"),
    "<directory>": re.compile(r"[A-Za-z0-9_./:=,+%@][A-Za-z0-9_./:=,+%@-]*"),
    "<endpoint>": re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.%+,=-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.%+,=-]*)*"),
}


def matches_allowlist_key(argv, key):
    parts = key.split()
    if len(parts) != len(argv):
        return False
    return all(
        PLACEHOLDERS[part].fullmatch(arg) if part in PLACEHOLDERS else part == arg
        for part, arg in zip(parts, argv)
    )


def view_command(binary, command, program):
    binary = shlex.quote(binary)
    args = command[len(program):]
    # Resolve executables in Bash, including its hash table. Functions and
    # aliases still run through the original shell invocation.
    return (
        f'if [[ "$(builtin type -t -- {program})" == file ]]; then '
        f'{binary} view -- "$(builtin type -p -- {program})"{args}; '
        f'else {command}; fi'
    )


def main():
    event = json.load(sys.stdin)
    if not isinstance(event, dict) or (
        event.get("hook_event_name") != "PreToolUse" or event.get("tool_name") != "Bash"
    ):
        return
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict) or tool_input.get("tty") is True:
        return
    command = tool_input.get("command")
    if not isinstance(command, str) or not SIMPLE_COMMAND.fullmatch(command):
        return

    approved = json.loads(ALLOWLIST.read_text(encoding="utf-8"))
    if not isinstance(approved, list):
        return

    binary = sys.argv[1]
    if not os.access(binary, os.X_OK):
        return
    program, *args = command.split()
    custom = next((entry for entry in approved
                   if isinstance(entry, dict) and entry.get("command") == command), None)
    if custom is not None:
        executable = custom.get("executable")
        if not isinstance(executable, str):
            return
        target = Path(executable)
        if (not target.is_absolute() or target.name != program or not target.is_file()
                or not os.access(target, os.X_OK)):
            return
        # The absolute tool path selects RTK's TOML dispatcher and trust rules.
        updated = shlex.join([binary, executable, *args])
    else:
        if not any(isinstance(entry, str) and entry.split(" ", 1)[0] == program for entry in approved):
            return
        cwd = tool_input.get("workdir", event.get("cwd"))
        if not isinstance(cwd, str) or not Path(cwd).is_absolute():
            return
        result = subprocess.run(
            [binary, "hook", "view-key", "--", program, *args], cwd=cwd,
            capture_output=True, text=True, timeout=1,
        )
        if result.returncode == 0:
            key = result.stdout.rstrip("\n")
            if command not in approved and (key not in approved or not matches_allowlist_key([program, *args], key)):
                return
            updated = view_command(binary, command, program)
        else:
            return

    tool_input["command"] = updated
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
