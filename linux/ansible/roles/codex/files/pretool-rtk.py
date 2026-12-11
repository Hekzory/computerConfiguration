"""Rewrite only explicitly approved, simple Codex Bash invocations."""

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

ALLOWLIST = Path(__file__).with_name("rtk-allowlist.json")
# A tilde inside HEAD~1 is literal. Keep shell expansions out of unquoted
# arguments, and accept regular expressions and globs inside single quotes.
SIMPLE_COMMAND = re.compile(
    r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?: (?:[A-Za-z0-9_./:=,+%@-]|(?<=[A-Za-z0-9_])~|'[^'\x00-\x1f\x7f]*')+)*"
)


PLACEHOLDERS = {
    "<number>": re.compile(r"[1-9][0-9]*"),
    "<word>": re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*"),
    "<directory>": re.compile(r"[A-Za-z0-9_./:=,+%@][A-Za-z0-9_./:=,+%@-]*"),
    "<endpoint>": re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.%+,=-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.%+,=-]*)*"),
    "<revision>": re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./~^@{}-]*"),
    "<glob>": re.compile(r"[A-Za-z0-9_./!*?\[\]{}@%+,=:][A-Za-z0-9_./!*?\[\]{}@%+,=:-]*"),
    "<pattern>": re.compile(r"[A-Za-z0-9_.^({\[][A-Za-z0-9_./:+=,@%|?*^$(){}\[\]!-]*"),
    "<depth>": re.compile(r"[0-9]+"),
}
PACKAGE = re.compile(r"(?:\.(?:/[A-Za-z0-9_./-]+)?|[A-Za-z0-9_][A-Za-z0-9_./-]*/[A-Za-z0-9_./-]+)")
LITERAL_VALUE = re.compile(r"[A-Za-z0-9_./:@+^\[][ -~]*")

# These are checked independently of the selected TOML filter. A custom
# filter must not be able to reuse a bundled key to approve another command.
OPTION_FORMS = {
    "rg --files <file-options>": (
        {"--hidden", "--no-ignore", "--no-ignore-vcs"},
        {**dict.fromkeys(("-g", "--glob", "--iglob"), PLACEHOLDERS["<glob>"]),
         "--max-depth": PLACEHOLDERS["<depth>"]},
        PLACEHOLDERS["<directory>"],
    ),
    "go test <test-options>": (
        {"-race", "-short", "-failfast"},
        {**dict.fromkeys(("-count", "-p"), PLACEHOLDERS["<number>"]),
         "-run": PLACEHOLDERS["<pattern>"], "-timeout": re.compile(r"(?:[0-9]+(?:ns|us|ms|s|m|h))+")},
        PACKAGE,
    ),
    "journalctl <tail-options>": (
        {"--no-pager", "-b", "-k", "--user", "--system"},
        {**dict.fromkeys(("-n", "--lines"), PLACEHOLDERS["<number>"]),
         **dict.fromkeys(("-u", "--unit"), re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@:-]*")),
         **dict.fromkeys(("--since", "--until", "-g", "--grep"), LITERAL_VALUE),
         "-o": re.compile(r"short(?:-iso(?:-precise)?)?")},
        None,
    ),
}


def matches_rg_search(argv, cwd):
    if argv[:2] != ["rg", "-n"]:
        return False
    positional = []
    args = iter(argv[2:])
    for arg in args:
        option, equals, value = arg.partition("=")
        if option in {"-g", "--glob", "--iglob"}:
            arg = value if equals else next(args, "")
        else:
            positional.append(arg)
        if not arg or arg.startswith("-") or not arg.isprintable():
            return False
    return bool(positional) and (len(positional) != 2 or (Path(cwd) / positional[1]).is_dir())


def matches_option_form(argv, key):
    *prefix, _ = key.split()
    if argv[:len(prefix)] != prefix:
        return False
    flags, values, positional = OPTION_FORMS[key]
    seen = set()
    args = iter(argv[len(prefix):])
    for arg in args:
        if not arg.startswith("-") and positional and positional.fullmatch(arg):
            continue
        option, equals, value = arg.partition("=")
        if option in values:
            value = value if equals else next(args, "")
            if not values[option].fullmatch(value):
                return False
        elif arg not in flags:
            return False
        seen.add(option)
    if prefix == ["journalctl"]:
        return "--no-pager" in seen and bool(seen & {"-n", "--lines"})
    return True


def matches_allowlist_key(argv, key, cwd):
    if key == "rg -n <search-options>":
        return matches_rg_search(argv, cwd)
    if argv[:2] in (["gh", "api"], ["glab", "api"]) and len(argv) > 2 and argv[2].lower() == "graphql":
        return False
    if key in OPTION_FORMS:
        return matches_option_form(argv, key)
    if key == "git diff --name-only <revisions-and-paths>":
        if argv[:3] != ["git", "diff", "--name-only"]:
            return False
        args = argv[3:]
        boundary = args.index("--") if "--" in args else len(args)
        return (
            boundary in (1, 2)
            and all(PLACEHOLDERS["<revision>"].fullmatch(arg) for arg in args[:boundary])
            and all(PLACEHOLDERS["<directory>"].fullmatch(arg) for arg in args[boundary + 1:])
        )
    parts = key.split()
    repeat = parts[-1].removesuffix("...") if parts and parts[-1].endswith(">...") else None
    if repeat:
        if len(argv) < len(parts):
            return False
        parts = parts[:-1] + [repeat] * (len(argv) - len(parts) + 1)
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
    program, *args = shlex.split(command)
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
            if command not in approved and (
                key not in approved or not matches_allowlist_key([program, *args], key, cwd)
            ):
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
