"""Conservative display filters for the Codex RTK allowlist."""

from itertools import groupby
import json
import os
from pathlib import Path
import re
from selectors import DefaultSelector, EVENT_READ
import signal
import subprocess
import sys
import unicodedata

MAX_CAPTURE = 2 * 1024 * 1024
NUMBER = r"[1-9][0-9]*"
DIRECTORY = r"[A-Za-z0-9_./:=,+%@][A-Za-z0-9_./:=,+%@-]*"
WORD = r"[A-Za-z0-9_][A-Za-z0-9_-]*"
ENDPOINT = r"[A-Za-z0-9_][A-Za-z0-9_.%+,=-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.%+,=-]*)*"

GIT_PATHS = {
    "git ls-files",
    "git ls-files --others --exclude-standard",
    "git ls-tree -r --name-only HEAD",
    "git diff --name-only",
    "git diff --cached --name-only",
    "git show --format= --name-only HEAD",
}
GIT_ADVICE = {
    b'  (use "git add <file>..." to include in what will be committed)\n',
    b'  (use "git add <file>..." to update what will be committed)\n',
    b'  (use "git restore <file>..." to discard changes in working directory)\n',
    b'  (use "git restore --staged <file>..." to unstage)\n',
}
TSV_CHECK = re.compile(
    rb"[^\t]+\t(?:pass|fail|pending|skipping|skipped|cancel|cancelled|neutral)"
    rb"\t[^\t]*\t[^\t]*(?:\t[^\t]*)?"
)
HTTP_LINK = re.compile(rb"https?://[A-Za-z0-9.:-]+/[!-~]+")
GO_RESULT = re.compile(
    r"(?:ok|\?)[ \t]+[A-Za-z0-9._~+/-]+[ \t]+(?:\(cached\)|[0-9.]+s|\[no test files\])"
)
JOURNAL_PREFIX = re.compile(
    r"(?:[A-Z][a-z]{2} [ 0-9][0-9] [0-9:]{8}|[0-9T:+.Z-]{19,35}) "
    r"[A-Za-z0-9_.-]+ [A-Za-z0-9_.@/-]+(?:\[[0-9]+\])?: "
)


def select_view(command, cwd):
    """Return the policy entry and a stdout transform for a reviewed command."""
    if command == "git status":
        return command, git_status
    if command in GIT_PATHS:
        return command, git_paths
    if command in {"go test", "go test ./..."}:
        return command, go_test
    if re.fullmatch(rf"gh pr checks {NUMBER}", command):
        return "gh pr checks <number>", gh_checks
    if match := re.fullmatch(rf"gh run view {NUMBER} (--log|--log-failed)", command):
        return f"gh run view <number> {match[1]}", gh_log
    if re.fullmatch(rf"journalctl --no-pager -n {NUMBER}", command):
        return "journalctl --no-pager -n <number>", journal
    if match := re.fullmatch(rf"(gh|glab) api ({ENDPOINT})( --paginate --slurp)?", command):
        tool, endpoint, pagination = match.groups()
        if endpoint.lower() != "graphql" and (tool == "gh" or not pagination):
            return f"{tool} api <endpoint>{pagination or ''}", compact_json

    for policy, pattern in (
        ("rg --files <directory>", rf"rg --files ({DIRECTORY})"),
        ("rg -l <word> <directory>", rf"rg -l {WORD} ({DIRECTORY})"),
        ("rg -n <word> <directory>", rf"rg -n {WORD} ({DIRECTORY})"),
        ("grep -Rn <word> <directory>", rf"grep -Rn {WORD} ({DIRECTORY})"),
        ("find <directory> -type f", rf"find ({DIRECTORY}) -type f"),
    ):
        match = re.fullmatch(pattern, command)
        if not match:
            continue
        directory = Path(match[1])
        if not directory.is_absolute():
            if not isinstance(cwd, str) or not Path(cwd).is_absolute():
                return None
            directory = Path(cwd) / directory
        if directory.is_dir():
            prefix = os.fsencode(match[1].rstrip("/") + "/")
            return policy, lambda output: path_prefix(output, prefix)
        return None
    return None


def text_lines(output):
    """Recognize LF-terminated text where line framing cannot hide control bytes."""
    if not output.endswith(b"\n"):
        return None
    try:
        text = output.decode("utf-8")
    except UnicodeError:
        return None
    if any(c not in "\n\t" and unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in text):
        return None
    return text[:-1].split("\n")


def smaller(original, compact):
    # Avoid adding framing to short output or when the byte reduction is marginal.
    return compact if len(compact) * 100 <= len(original) * 95 else original


def path_prefix(output, prefix):
    lines = text_lines(output)
    if not lines or len(lines) < 2:
        return output
    rows = output[:-1].split(b"\n")
    if not all(row.startswith(prefix) for row in rows):
        return output
    body = b"".join(row[len(prefix):] + b"\n" for row in rows)
    return smaller(output, b"Prefix on every following line: " + prefix + b"\n" + body)


def git_status(output):
    # Match the entire line, including the native LF, and copy all other bytes.
    lines = output.split(b"\n")
    kept = [line for line in lines[:-1] if line + b"\n" not in GIT_ADVICE]
    return b"\n".join([*kept, lines[-1]])


def git_paths(output):
    lines = text_lines(output)
    if not lines:
        return output
    result = ["Paths grouped by directory. Prepend the heading to each indented name (. means no prefix).\n"]
    previous = None
    for line in lines:
        if not line or line.endswith("/") or "\t" in line:
            return output
        if line.startswith('"'):
            result.append(line + "\n")
            previous = None
            continue
        parent, slash, name = line.rpartition("/")
        directory = parent + slash if slash else "."
        if directory != previous:
            result.append(directory + "\n")
            previous = directory
        result.append("\t" + name + "\n")
    return smaller(output, "".join(result).encode())


def gh_checks(output):
    if not text_lines(output):
        return output
    lines = output[:-1].split(b"\n")
    if not all(TSV_CHECK.fullmatch(line) for line in lines):
        return output
    rows = [line.split(b"\t") for line in lines]
    urls = [row[3] for row in rows if row[3]]
    if len(urls) < 3 or not all(HTTP_LINK.fullmatch(url) for url in urls):
        return output
    directory = os.path.commonprefix(urls).rpartition(b"/")[0]
    # Require a full common host and at least one path component.
    if not HTTP_LINK.fullmatch(directory):
        return output
    prefix = directory + b"/"
    result = [b"Shared link prefix (field 4, @/): " + json.dumps(prefix.decode("ascii")).encode() + b"\n"]
    for row in rows:
        if row[3]:
            row[3] = b"@/" + row[3][len(prefix):]
        result.append(b"\t".join(row) + b"\n")
    return smaller(output, b"".join(result))


def group_prefixes(output, prefix_of):
    lines = text_lines(output)
    if not lines:
        return output
    result = ["Shared prefixes, then original line suffixes:\n"]
    for prefix, rows in groupby(lines, prefix_of):
        if not prefix:
            return output
        suffixes = [row[len(prefix):] for row in rows]
        result.append(f"{json.dumps(prefix, ensure_ascii=False)} × {len(suffixes)}\n")
        result.extend(suffix + "\n" for suffix in suffixes)
    return smaller(output, "".join(result).encode())


def gh_log(output):
    def prefix(line):
        job, _, rest = line.partition("\t")
        step, separator, _ = rest.partition("\t")
        return job + "\t" + step + "\t" if job and step and separator else ""
    return group_prefixes(output, prefix)


def go_test(output):
    return group_prefixes(output, lambda line: line[:line.rfind("/") + 1] if GO_RESULT.fullmatch(line) else "")


def journal(output):
    def prefix(line):
        match = JOURNAL_PREFIX.match(line)
        return match[0] if match else ""
    return group_prefixes(output, prefix)


def invalid_json_constant(value):
    raise ValueError(f"{value} is not valid JSON")


def compact_json(output):
    try:
        text = output.decode("utf-8")
        if not text.lstrip(" \t\r\n").startswith(("{", "[")):
            return output
        json.loads(text, parse_constant=invalid_json_constant,
                   parse_int=lambda _: None, parse_float=lambda _: None)
    except (ValueError, RecursionError):
        return output

    result = bytearray()
    quoted = escaped = False
    for byte in output:
        if quoted:
            result.append(byte)
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                quoted = False
        elif byte == 34:
            quoted = True
            result.append(byte)
        elif byte not in b" \t\r\n":
            result.append(byte)
    if output.endswith(b"\n"):
        result.append(10)
    return smaller(output, bytes(result))


def run_filtered(executable, argv, transform, stdout, stderr):
    """Run once, preserve diagnostics immediately, and bound the stdout buffer."""
    with subprocess.Popen(argv, executable=executable, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as child, DefaultSelector() as selector:
        selector.register(child.stdout, EVENT_READ)
        selector.register(child.stderr, EVENT_READ)
        output = bytearray()
        raw = warned = False
        while selector.get_map():
            for key, _ in selector.select():
                stream = key.fileobj
                chunk = os.read(key.fd, 64 * 1024)
                if not chunk:
                    selector.unregister(stream)
                elif stream is child.stderr:
                    stderr.write(chunk)
                    stderr.flush()
                    warned = True
                elif raw:
                    stdout.write(chunk)
                    stdout.flush()
                else:
                    output.extend(chunk)
                    if len(output) > MAX_CAPTURE:
                        stdout.write(output)
                        stdout.flush()
                        output.clear()
                        raw = True
        status = child.wait()
    if not raw:
        payload = bytes(output)
        stdout.write(payload if status or warned else transform(payload))
    return status


def main():
    executable, *argv = sys.argv[1:]
    selected = select_view(" ".join(argv), os.getcwd())
    if not selected or os.environ.get("RTK_DISABLED") == "1" or any(
        stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)
    ):
        os.execv(executable, argv)
    status = run_filtered(executable, argv, selected[1], sys.stdout.buffer, sys.stderr.buffer)
    if status < 0:
        sys.stdout.buffer.flush()
        child_signal = -status
        if child_signal not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(child_signal, signal.SIG_DFL)
        os.kill(os.getpid(), child_signal)
    return status


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FileNotFoundError as err:
        print(f"{err.filename}: command not found", file=sys.stderr)
        sys.exit(127)
    except PermissionError as err:
        print(err, file=sys.stderr)
        sys.exit(126)
