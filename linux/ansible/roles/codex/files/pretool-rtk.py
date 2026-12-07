"""Rewrite only explicitly approved, simple Codex Bash invocations."""

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

sys.dont_write_bytecode = True
try:
    from rtk_views import select_view
except ImportError:
    sys.exit(0)


ALLOWLIST = Path(__file__).with_name("rtk-allowlist.json")
SIMPLE_COMMAND = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?: [A-Za-z0-9_./:=,+%@-]+)*")


def view_command(command):
    program = command.split(" ", 1)[0]
    runner = shlex.quote(str(Path(__file__).with_name("rtk_views.py")))
    # Resolve the executable in the execution shell, including Bash's hash table.
    # Functions and aliases retain the original shell invocation.
    return (
        f'if [[ "$(builtin type -t -- {program})" == file ]]; then '
        f'/usr/bin/python3 -B {runner} "$(builtin type -p -- {program})" {command}; '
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
        updated = shlex.join([binary, executable, *args])
    else:
        cwd = tool_input.get("workdir", event.get("cwd"))
        view = select_view(command, cwd)
        if view and (view[0] in approved or command in approved):
            if not Path(__file__).with_name("rtk_views.py").is_file() or not os.access(binary, os.X_OK):
                return
            updated = view_command(command)
        elif command in approved:
            updated = stock_command(binary, command)
            if updated is None:
                return
        else:
            return

    tool_input["command"] = updated
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "updatedInput": tool_input,
    }}))


def stock_command(binary, command):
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
    return shlex.join([binary, *replacement.removeprefix(prefix).split()])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
