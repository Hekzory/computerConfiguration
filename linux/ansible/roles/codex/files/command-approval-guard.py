"""Require a shell form in which Codex can see the managed checkpoint."""

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path, PurePath

REQUIREMENTS = Path("/etc/codex/requirements.toml")
DYNAMIC = "\0"
HTTP_READ = {"GET", "HEAD", "OPTIONS"}
HTTP_WRITE = {"POST", "PUT", "PATCH", "DELETE"}
METHOD_FLAGS = {"-X", "--method"}
BODY_FLAGS = {"-f", "-F", "--field", "--raw-field", "--input", "--form"}
API_VALUES = METHOD_FLAGS | BODY_FLAGS | {
    "-H", "--header", "--hostname", "--cache", "-p", "--preview", "-q", "--jq",
    "-t", "--template", "--output", "--placeholder",
}
API_SWITCHES = {
    "-h", "--help", "-i", "--include", "--paginate", "--silent", "--slurp",
    "--verbose", "--allow-escape-sequences",
}
GIT_GLOBAL_VALUES = {
    "-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix",
}
GIT_COMMIT_VALUES = {
    "-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message",
    "--author", "--date", "--cleanup", "--trailer", "-t", "--template", "--fixup", "--squash",
    "--pathspec-from-file",
}
KUBE_GLOBAL_VALUES = {
    "--as", "--as-group", "--as-uid", "--as-user-extra", "--cache-dir", "--certificate-authority",
    "--client-certificate", "--client-key", "--cluster", "--context", "--kubeconfig", "--kuberc",
    "--log-flush-frequency", "-n", "--namespace", "--password", "--profile", "--profile-output",
    "--proxy-url", "--request-timeout", "-s", "--server", "--tls-server-name", "--token", "--user",
    "--username", "-v", "--v", "--vmodule",
}


def shell_tree(command, dialect="bash"):
    result = subprocess.run(
        ["/usr/bin/shfmt", "-ln", dialect, "--to-json"],
        input=command, text=True, capture_output=True, check=True, timeout=4,
    )
    tree = json.loads(result.stdout)
    source = command.encode()
    for node in syntax_nodes(tree):
        if node.get("Type") == "BinaryCmd" and isinstance(node.get("Op"), int):
            # Older shfmt versions emit a numeric token. Its source offset
            # identifies the operator without depending on the token enum.
            offset = node["OpPos"]["Offset"]
            operator = re.match(rb"&&|[|][|&]?", source[offset:offset + 2])
            if operator:
                node["Op"] = operator[0].decode("ascii")
    return tree


def word_value(parts, quoted=False):
    pieces = []
    for part in parts:
        kind = part["Type"]
        if kind == "Lit":
            escaped = r'\\([$"\\\x60\n])' if quoted else r"\\(.)"
            pieces.append(re.sub(escaped, r"\1", part.get("Value", ""), flags=re.DOTALL))
        elif kind == "SglQuoted":
            value = part.get("Value", "")
            if part.get("Dollar"):
                value = re.sub(r"\\x([0-9a-fA-F]{1,2})", lambda match: chr(int(match[1], 16)), value)
            pieces.append(value)
        elif kind == "DblQuoted" and not part.get("Dollar"):
            pieces.append(word_value(part.get("Parts", []), quoted=True))
        else:
            pieces.append(DYNAMIC)
    return "".join(pieces)


def plain_word(part, quoted=False):
    kind = part["Type"]
    if kind == "Lit":
        value = part.get("Value", "")
        if quoted:
            return not re.search(r'\\[$"\\\x60\n]', value)
        return not value.startswith("=") and not re.search(r"[{}*?\[\]\\~^#$\x60]", value)
    if kind == "DblQuoted":
        return not part.get("Dollar") and all(plain_word(p, quoted=True) for p in part.get("Parts", []))
    return kind == "SglQuoted" and not part.get("Dollar")


def plain_statement(statement):
    """Whether Codex can split this statement into literal command arguments."""
    if any(statement.get(key) for key in ("Redirs", "Background", "Negated", "Coprocess", "Comments")):
        return False
    command = statement.get("Cmd", {})
    if command.get("Type") == "BinaryCmd":
        return command["Op"] in {"&&", "||", "|"} and all(
            plain_statement(command[side]) for side in ("X", "Y")
        )
    args = command.get("Args", [])
    return (
        command.get("Type") == "CallExpr"
        and not command.get("Assigns")
        and bool(args)
        and len(args[0]["Parts"]) == 1
        and args[0]["Parts"][0]["Type"] == "Lit"
        and all(plain_word(part) for word in args for part in word["Parts"])
    )


def syntax_nodes(node):
    if isinstance(node, dict):
        if "Type" in node:
            yield node
        for child in node.values():
            yield from syntax_nodes(child)
    elif isinstance(node, list):
        for child in node:
            yield from syntax_nodes(child)


def calls(tree):
    return (node for node in syntax_nodes(tree) if node.get("Type") == "CallExpr" and node.get("Args"))


def split_flags(args, value_flags):
    """Return the index of the first positional argument."""
    index = 0
    while index < len(args) and args[index].startswith("-") and args[index] != "-":
        arg = args[index]
        if arg == "--":
            return index + 1
        index += 2 if arg in value_flags else 1
    return index


def unwrapped(args):
    while args:
        program = PurePath(args[0]).name
        args_after = args[1:]
        if program == "command":
            if args_after[:1] in (["-v"], ["-V"]):
                return []
            args = args_after[split_flags(args_after, set()):]
        elif program == "env":
            args = args_after[split_flags(args_after, {"-u", "--unset", "-C", "--chdir", "-a", "--argv0"}):]
            while args and re.match(r"^[A-Za-z_][A-Za-z_0-9]*=", args[0]):
                args = args[1:]
        elif program == "exec":
            args = args_after[split_flags(args_after, {"-a"}):]
        elif program == "timeout":
            args = args_after[split_flags(args_after, {"-k", "--kill-after", "-s", "--signal"}) + 1:]
        else:
            return args
    return args


def has_flag(args, flag, valued=()):
    index = 0
    while index < len(args) and args[index] != "--":
        if args[index] == flag:
            return True
        index += 2 if args[index] in valued else 1
    return False


def git_prefix(args):
    args = args[split_flags(args, GIT_GLOBAL_VALUES):]
    match args:
        case ["commit", *flags] if has_flag(flags, "--amend", GIT_COMMIT_VALUES):
            return ["commit", "--amend"]
        case ["reset", *flags] if has_flag(flags, "--hard"):
            return ["reset", "--hard"]
        case ["remote", *flags]:
            return ["remote", *flags[split_flags(flags, set()):]]
    return args


def api_flags(args):
    methods = []
    endpoints = []
    has_body = False
    dynamic_option = False
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            endpoints.extend(args[index:])
            break
        if arg.startswith("--"):
            flag, equals, attached = arg.partition("=")
            options = [(flag, attached if equals else None)]
        elif arg.startswith("-") and arg != "-":
            options = []
            for position, letter in enumerate(arg[1:], 1):
                flag = "-" + letter
                if flag in API_VALUES:
                    options.append((flag, arg[position + 1:].removeprefix("=") or None))
                    break
                options.append((flag, None))
        else:
            endpoints.append(arg)
            dynamic_option |= arg.startswith(DYNAMIC)
            continue
        for flag, value in options:
            if flag in API_SWITCHES:
                continue
            if flag not in API_VALUES:
                raise ValueError("unknown API option")
            if value is None:
                if index == len(args):
                    raise ValueError("missing API option value")
                value = args[index]
                index += 1
            if flag in METHOD_FLAGS:
                methods.append(value)
            if flag in BODY_FLAGS:
                has_body = True
    return methods, endpoints, has_body, dynamic_option


def api_problem(program, args):
    guide = f"Run {program} api --method METHOD ENDPOINT as a separate call for a write."
    try:
        methods, endpoints, has_body, dynamic_option = api_flags(args)
    except ValueError:
        return f"Cannot determine the {program} api request. Use explicit options. {guide}"
    if len(set(methods)) > 1:
        return f"Conflicting HTTP methods. {guide}"
    if dynamic_option:
        return f"Provide a literal API endpoint or put a dynamic read endpoint after --. {guide}"
    if methods and methods[0] in HTTP_READ:
        return None
    if methods or has_body or "graphql" in endpoints:
        if len(methods) != 1 or args[0] not in METHOD_FLAGS or args[1] not in HTTP_WRITE:
            return guide
        if not endpoints or any(endpoint.startswith(DYNAMIC) for endpoint in endpoints):
            return f"Provide a literal API endpoint. {guide}"
    return None


def values(token):
    return [token["token"]] if "token" in token else token["any_of"]


def matches(args, pattern):
    return len(args) >= len(pattern) and all(arg in values(token) for arg, token in zip(args, pattern))


def jira_prefix(program, args, paths, cwd):
    name = PurePath(program).name
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", name):
        index = split_flags(args, {"-W", "-X", "-m", "-c"})
        if any(flag in {"-c", "-m"} for flag in args[:index]):
            return None
        script = args[index:index + 1]
        rest = args[index + 1:]
    elif name == "jira.py":
        script, rest = [program], args
    else:
        return None
    for path in script:
        # Match the installed alias and target, including a relative invocation
        # or the usual $HOME spelling. Require the direct absolute form later.
        if path.startswith((DYNAMIC + "/", "~/")):
            suffix = "/" + path.split("/", 1)[1]
            path = next((known for known in paths if known.endswith(suffix)), path)
        elif path not in paths and DYNAMIC not in path:
            candidate = Path(cwd, path).resolve()
            path = next((known for known in paths if candidate == Path(known).resolve()), path)
        if path in paths:
            return ["python" if name == "python" else "python3", path, *rest]
    return None


def canonical_args(argv, rules, cwd):
    program = PurePath(argv[0]).name
    args = argv[1:]
    if program == "git":
        args = git_prefix(args)
    elif program == "kubectl":
        args = args[split_flags(args, KUBE_GLOBAL_VALUES):]
        if args[:1] == ["rollout"]:
            rest = args[1:]
            args = ["rollout", *rest[split_flags(rest, KUBE_GLOBAL_VALUES):]]
    elif program in {"gh", "glab"}:
        args = args[split_flags(args, {"-R", "--repo", "--hostname"}):]
        if program == "glab" and args[:1] in (["pipeline"], ["pipe"]):
            args = ["ci", *args[1:]]
    else:
        paths = sorted({path for rule in rules if matches(["python3"], rule["pattern"][:1])
                        and len(rule["pattern"]) > 1 for path in values(rule["pattern"][1])})
        if paths:
            jira = jira_prefix(argv[0], args, paths, cwd)
            if jira:
                return jira
    return [program, *args]


def problem(tree, rules, cwd, nested=False):
    # Codex's Bash parser discards the entire split if one statement needs
    # shell evaluation. A nested shell is also opaque to the outer check.
    visible_to_codex = not nested and not tree.get("Last") and all(
        plain_statement(statement) for statement in tree.get("Stmts", [])
    )
    for call in calls(tree):
        words = call["Args"]
        original = [word_value(word["Parts"]) for word in words]
        argv = unwrapped(original)
        if not argv:
            continue
        program = PurePath(argv[0]).name
        if program in {"bash", "sh", "zsh"}:
            for index, arg in enumerate(argv[1:-1], 1):
                if not arg.startswith("-") or arg == "--":
                    break
                if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", arg) and DYNAMIC not in argv[index + 1]:
                    dialect = "zsh" if program == "zsh" else "bash"
                    if reason := problem(shell_tree(argv[index + 1], dialect), rules, cwd, nested=True):
                        return reason
                    break
        normalized = canonical_args(argv, rules, cwd)
        api_is_managed = normalized[1:2] == ["api"] and any(
            len(rule["pattern"]) >= 4 and matches(normalized[:2], rule["pattern"][:2])
            for rule in rules
        )
        if api_is_managed and (reason := api_problem(normalized[0], normalized[2:])):
            return reason
        required = next((rule for rule in rules if matches(normalized, rule["pattern"])), None)
        if required is None:
            continue
        prefix_length = len(required["pattern"])
        if visible_to_codex and normalized[:prefix_length] == original[:prefix_length]:
            continue
        if required["decision"] == "forbidden":
            return required["justification"]
        prefix = " ".join(normalized[:prefix_length])
        hint = " Quote values with shell metacharacters and resolve variables in a separate call."
        if program == "git":
            hint += (" Use the tool's working directory for Git. If an option changes the repository "
                     "or transport, ask the user to run that exact command.")
        elif api_is_managed:
            hint += " For a specific host, put --hostname after the method."
        return f"Run {prefix} as a separate literal command for human approval.{hint}"
    return None


def main():
    event = json.load(sys.stdin)
    if event.get("tool_name") != "Bash":
        return
    command = event["tool_input"]["command"]
    path = Path(sys.argv[1]) if len(sys.argv) == 2 else REQUIREMENTS
    try:
        rules = tomllib.loads(path.read_text())["rules"]["prefix_rules"]
        human_rules = [r for r in rules if r["decision"] in {"prompt-user", "forbidden"}]
        reason = problem(shell_tree(command), human_rules, event.get("cwd") or ".")
    except (OSError, ValueError, subprocess.SubprocessError):
        reason = "Could not check managed command approvals. Run a valid separate Bash command or check the system rules and shfmt installation."
    if reason:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }}))


if __name__ == "__main__":
    main()
