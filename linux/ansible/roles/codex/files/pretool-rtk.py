"""Rewrite only explicitly approved, simple Codex Bash invocations."""

import json
import os
import re
import sys

ALLOWLIST = os.path.join(os.path.dirname(__file__), "rtk-allowlist.json")
SEARCH = "rg -n <search-options>"
GIT_GREP = "git grep <numbered-search>"
NUMBERED_FILES = {"nl -ba <file>", "cat -n <file>"}
PIPE_KEYS = {
    "head": {SEARCH, GIT_GREP, "rg --files <directory>", "rg --files <file-options>", *NUMBERED_FILES},
    "sed": NUMBERED_FILES,
}
SED = re.compile(r"sed -n '([1-9][0-9]{0,18}),([1-9][0-9]{0,18})p'")
HEAD = re.compile(r"head(?: (?:-n ?|-|--lines[= ])([1-9][0-9]{0,18}))?")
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


def literal(value):
    return bool(value) and not value.startswith("-") and value.isprintable()


def matches_rg_search(argv, cwd):
    if len(argv) < 3 or argv[0] != "rg" or argv[1] not in {"-n", "-ni", "-in", "-i"}:
        return False
    positional = []
    numbered = False
    args = iter(argv[1:])
    for arg in args:
        if arg in {"-n", "-ni", "-in", "-i", "--hidden"}:
            numbered |= arg in {"-n", "-ni", "-in"}
            continue
        option, equals, value = arg.partition("=")
        if option in {"-m", "-M", "--max-count", "--max-columns"}:
            count = value if equals else next(args, "")
            if not PLACEHOLDERS["<number>"].fullmatch(count):
                return False
            continue
        if re.fullmatch(r"-[mM][1-9][0-9]*", arg):
            continue
        if option in {"-g", "--glob", "--iglob"}:
            arg = value if equals else next(args, "")
        elif arg.startswith("-g"):
            arg = arg[2:]
        else:
            positional.append(arg)
        if not literal(arg):
            return False
    return numbered and bool(positional) and (
        len(positional) != 2 or os.path.isdir(os.path.join(cwd, positional[1]))
    )


def matches_git_grep(argv):
    if argv[:2] != ["git", "grep"]:
        return False
    numbered = explicit = False
    args = iter(argv[2:])
    for arg in args:
        if arg == "-e":
            if not literal(next(args, "")):
                return False
            explicit = True
        elif re.fullmatch(r"-[niEF]+", arg):
            numbered |= "n" in arg
        else:
            if not explicit:
                if not literal(arg):
                    return False
                arg = next(args, None)
            break
    else:
        return numbered and explicit
    if arg is not None and arg != "--":
        if not PLACEHOLDERS["<revision>"].fullmatch(arg):
            return False
        arg = next(args, None)
    return numbered and (arg is None or (arg == "--" and all(literal(path) for path in args)))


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
    if key == SEARCH:
        return matches_rg_search(argv, cwd)
    if key == GIT_GREP:
        return matches_git_grep(argv)
    if key in NUMBERED_FILES:
        return (len(argv) == 3 and argv[:2] == key.split()[:2] and literal(argv[2])
                and os.path.isfile(os.path.join(cwd, argv[2])))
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


def native_key(binary, argv, cwd, pipeline):
    # Most Bash events do not need a process or even the subprocess module.
    import subprocess

    options = []
    if pipeline:
        tool, value = pipeline
        options = ["--head"] if tool == "head" else ["--sed", value]
    try:
        result = subprocess.run(
            [binary, "hook", "view-key", *options, "--", *argv],
            cwd=cwd, capture_output=True, text=True, timeout=1, check=False,
        )
    except subprocess.TimeoutExpired:
        return None
    return result.stdout.rstrip("\n") if result.returncode == 0 else None


def view_command(binary, original, command, program, pipeline):
    import shlex

    # Resolve executables in the original shell, including its hash table.
    # Preserve the original invocation for functions, aliases and missing tools.
    condition = f'[[ "$(builtin type -t -- {program})" == file ]]'
    options = ""
    executable = f'"$(builtin type -p -- {program})"'
    if pipeline:
        tool, value = pipeline
        condition += f' && [[ "$(builtin type -t -- {tool})" == file ]]'
        options = f'--{tool} {value} --pipefail="$([[ -o pipefail ]] && builtin printf true || builtin printf false)" '
        executable = f'"$(builtin type -p -- {tool})" ' + executable
    return (
        f'if {condition}; then '
        f'{shlex.quote(binary)} view {options}-- {executable}{command[len(program):]}; '
        f'else {original}; fi'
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
    original = tool_input.get("command")
    if not isinstance(original, str):
        return
    command = original
    pipeline = None
    if not SIMPLE_COMMAND.fullmatch(command):
        # Split only a final, static selector. Earlier quoted pipes stay literal.
        left, _, right = command.rpartition("|")
        command = left.rstrip(" ")
        numbered = command.startswith(("nl -ba ", "cat -n "))
        if not (numbered or command.startswith(("rg ", "git grep "))) or not SIMPLE_COMMAND.fullmatch(command):
            return
        right = right.lstrip(" ")
        if head := HEAD.fullmatch(right):
            pipeline = ("head", head[1] or "10")
        elif numbered and (sed := SED.fullmatch(right)) and int(sed[1]) <= int(sed[2]):
            pipeline = ("sed", f"{sed[1]},{sed[2]}p")
        else:
            return

    with open(ALLOWLIST, encoding="utf-8") as stream:
        approved = json.load(stream)
    if not isinstance(approved, list):
        return
    program = command.partition(" ")[0]
    custom = next((entry for entry in approved
                   if isinstance(entry, dict) and entry.get("command") == command), None)
    if custom is None and not any(
        isinstance(entry, str) and entry.partition(" ")[0] == program for entry in approved
    ):
        return
    binary = sys.argv[1]
    if not os.access(binary, os.X_OK):
        return

    import shlex

    argv = shlex.split(command)
    if custom is not None:
        executable = custom.get("executable")
        if pipeline or not isinstance(executable, str):
            return
        if (not os.path.isabs(executable) or os.path.basename(executable) != program
                or not os.path.isfile(executable) or not os.access(executable, os.X_OK)):
            return
        updated = shlex.join([binary, executable, *argv[1:]])
    else:
        cwd = tool_input.get("workdir", event.get("cwd"))
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            return
        candidates = None
        if pipeline or command not in approved:
            # Limit the native lookup to viable shapes. Its returned key
            # must still match this argv and the user's allowlist.
            candidates = {
                entry for entry in approved
                if isinstance(entry, str) and entry.partition(" ")[0] == program
                and (not pipeline or entry in PIPE_KEYS[pipeline[0]])
                and matches_allowlist_key(argv, entry, cwd)
            }
            if not candidates:
                return
        key = native_key(binary, argv, cwd, pipeline)
        if not key or (candidates is not None and key not in candidates):
            return
        updated = view_command(binary, original, command, program, pipeline)

    tool_input["command"] = updated
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "updatedInput": tool_input,
    }}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError):
        pass
