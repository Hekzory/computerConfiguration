"""Check the real RTK binary, with fixture tool executables and a scratch history."""

import importlib.util
import json
import os
from pathlib import Path
import select
import shlex
import signal
import subprocess
import sys
import tempfile
from unittest.mock import patch

FILES = Path(__file__).resolve().parents[1]
RTK = Path(sys.argv[1]).resolve()


def install_user_filters(config, env):
    sys.path.insert(0, str(FILES))
    spec = importlib.util.spec_from_file_location("configure_rtk", FILES / "configure-rtk.py")
    configure = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(configure)
    legacy = FILES / "rtk-filters.toml"
    config.parent.mkdir(parents=True)
    config.write_bytes(legacy.read_bytes())
    with patch.dict(os.environ, env, clear=True):
        assert configure.configure_policy(
            Path(env["HOME"]), Path(__file__).with_name("filters.toml"), legacy, FILES / "rtk-allowlist.json",
        )


# Each symbolic entry gets one concrete argv. Literal entries use their own argv.
EXAMPLES = {
    "gh pr checks <number>": "gh pr checks 123",
    "gh run view <number> --log": "gh run view 123 --log",
    "gh run view <number> --log-failed": "gh run view 123 --log-failed",
    "rg --files <directory>": "rg --files project/components/generated",
    "rg -l <word> <directory>": "rg -l word project/components/generated",
    "grep -Rn <word> <directory>": "grep -Rn word project/components/generated",
    "find <directory> -type f": "find project/components/generated -type f",
    "gh api <endpoint>": "gh api repos/owner/project",
    "gh api <endpoint> --paginate --slurp": "gh api repos/owner/project --paginate --slurp",
    "glab api <endpoint>": "glab api projects/123",
    "journalctl --no-pager -n <number>": "journalctl --no-pager -n 40",
    "rg --files <file-options>": "rg --files --hidden -g '!*.lock' project/components/generated",
    "rg -l <pattern> <directory>": "rg -l 'word|term' project/components/generated",
    "rg -n <search-options>": r"rg -n '\bword\s+term|two words' -g '*.py' 'some folder' src",
    "git grep <numbered-search>": "git grep -nE 'word|term' HEAD -- project",
    "nl -ba <file>": "nl -ba 'source file'",
    "cat -n <file>": "cat -n 'source file'",
    "git ls-files -- <directory>...": "git ls-files -- project/components/generated docs",
    "git ls-tree -r --name-only <revision>": "git ls-tree -r --name-only master",
    "git ls-tree -r --name-only <revision> <directory>...": "git ls-tree -r --name-only HEAD project/components/generated docs",
    "git diff --name-only <revisions-and-paths>": "git diff --name-only master HEAD -- project/components/generated",
    "find <directory> -maxdepth <depth> -type f": "find project/components/generated -maxdepth 2 -type f",
    "find <directory> -name <glob> -type f": "find project/components/generated -name '*.txt' -type f",
    "find <directory> -type f -name <glob>": "find project/components/generated -type f -name '*.txt'",
    "go test <test-options>": "go test -race ./...",
    "journalctl <tail-options>": "journalctl -b -k --since '3 minutes ago' --no-pager -n 45 -g 'usb|Bluetooth' -o short-iso",
}

ROOT_PATH = b"project/components/generated/"
GIT_STATUS = b'On branch main\n  (use "git restore <file>..." to discard changes in working directory)\n\tpath-\xff.txt\n'
GIT_PATHS = (ROOT_PATH + b"one.txt\n" + ROOT_PATH + b"two.txt\n") * 12
GH_LOG = b"Build all components\tRetrieve test dependencies\t2026-03-01T04:05:06Z  test details\n" * 12
GH_CHECKS = b"".join(
    f"job {n}\tpass\t7s\thttps://fixture.example/owner/project/actions/runs/12345/job/{n}\t\n".encode()
    for n in range(10)
) + b"no-op\tskipping\t0\t\t\n"
PRETTY = json.dumps([{"note": "exact  spaces", "number": 9007199254740993123}] * 5, indent=4).encode()
GO_RESULTS = b"".join(f"ok\texample.com/large-tree/components/subsystem/pkg{n:02}\t0.002s\n".encode()
                      for n in range(10))
JOURNAL = b"Dec 07 12:34:56 lab service[111]: result accepted\n" * 10
GREP = (b"HEAD:" + ROOT_PATH + b"source file:12: a:34:match\n") * 16
NUMBERED = b"".join(f"{n:6}\t".encode() + (b"\t  code  \n" if n % 2 else b"\n") for n in range(1, 41))

# It executes exactly once and only replays bytes from the fixture directory.
TOOL = """#!/usr/bin/env python3
import os
from pathlib import Path
import signal
import sys
Path(os.environ["RTK_TEST_CALLS"]).open("ab").write(b"x")
if "RTK_TEST_ARGV" in os.environ:
    import json
    assert sys.argv[1:] == json.loads(os.environ["RTK_TEST_ARGV"])
sys.stdout.buffer.write(Path(os.environ["RTK_TEST_OUT"]).read_bytes())
sys.stdout.buffer.flush()
sys.stderr.buffer.write(Path(os.environ["RTK_TEST_ERR"]).read_bytes())
sys.stderr.buffer.flush()
if os.environ.get("RTK_TEST_WAIT"):
    sys.stdin.buffer.read(1)
if os.environ.get("RTK_TEST_TAIL"):
    sys.stdout.buffer.write(b"third")
if os.environ["RTK_TEST_STATUS"] == "signal":
    os.kill(os.getpid(), signal.SIGTERM)
sys.exit(int(os.environ["RTK_TEST_STATUS"]))
"""


def payload(argv):
    program, *args = argv
    if program in ("nl", "cat"):
        return NUMBERED
    if argv[:2] == ["git", "grep"]:
        return GREP
    if program == "git":
        return GIT_STATUS if args == ["status"] else GIT_PATHS
    if args[0] == "api":
        return PRETTY
    if program == "gh":
        return GH_LOG if args[0] == "run" else GH_CHECKS
    if program == "go":
        return GO_RESULTS
    if program == "journalctl":
        return JOURNAL
    if "-n" in args or "-Rn" in args:
        return (ROOT_PATH + b"file.txt:33:exact  text and trailing details\n") * 12
    return GIT_PATHS


PROJECT_RULE = """schema_version = 1

[filters.reconfigurable]
match_command = '^fixture-view inspect$'

[filters.reconfigurable.view]
min_savings_percent = 0
min_savings_bytes = 0

[filters.reconfigurable.view.operation]
kind = "strip-exact-lines"
lines = ["decorative first line"]

[[tests.reconfigurable]]
name = "drop the configured whole line"
input = "decorative first line\\nimportant detail\\n"
expected = "important detail"

"""


def restore_groups(grouped):
    rows = iter(grouped.split(b"\n")[1:-1])
    restored = bytearray()
    for header in rows:
        path, count = header.rsplit(" × ".encode(), 1)
        for _ in range(int(count)):
            restored.extend(json.loads(path).encode() + next(rows) + b"\n")
    return bytes(restored)


def restore_search(output):
    title, *lines = output.splitlines(keepends=True)
    if title.startswith(b"Prefix on every following line: "):
        prefix = title.removeprefix(b"Prefix on every following line: ").removesuffix(b"\n")
        return b"".join(prefix + line for line in lines)
    if title.startswith(b"Shared prefixes,"):
        return restore_groups(output)
    assert title == b"File headings apply to the following numbered matches.\n"
    restored = bytearray()
    prefix = None
    for line in lines:
        path, _, suffix = line.partition(b":")
        if path.isdigit():
            assert prefix
            restored.extend(prefix + line)
        elif suffix == b"\n":
            prefix = path + b":"
        else:
            prefix = None
            restored.extend(line)
    return bytes(restored)


def main():
    policy = json.loads((FILES / "rtk-allowlist.json").read_text())
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        directory = root / ROOT_PATH.decode()
        directory.mkdir(parents=True)
        (root / "source file").touch()
        tools = root / "tools"
        tools.mkdir()
        gate = root / ".codex/hooks/gate/rtk"
        gate.parent.mkdir(parents=True)
        gate.write_bytes((FILES / "rtk-gate.sh").read_bytes())
        gate.chmod(0o700)
        for name in ("pretool-rtk.py", "rtk-allowlist.json"):
            (root / ".codex/hooks" / name).write_bytes((FILES / name).read_bytes())
        binary = root / ".local/bin/rtk"
        binary.parent.mkdir(parents=True)
        binary.symlink_to(RTK)
        stdout, stderr, calls = (root / name for name in ("stdout.bin", "stderr.bin", "calls"))
        calls.write_bytes(b"")
        env = {
            "PATH": os.environ["PATH"], "HOME": temporary, "LC_ALL": "C.UTF-8",
            "XDG_DATA_HOME": str(root / "data"), "XDG_CONFIG_HOME": str(root / "config"),
            "RTK_DB_PATH": str(root / "history.db"), "RTK_TELEMETRY_DISABLED": "1",
            "RTK_TEST_OUT": str(stdout), "RTK_TEST_ERR": str(stderr), "RTK_TEST_CALLS": str(calls),
        }

        def run(*argv, **extra):
            return subprocess.run([RTK, *argv], env={**env, **extra}, cwd=root,
                                  capture_output=True, timeout=15)

        def invoke(argv, raw, warning=b"", status="0", **extra):
            stdout.write_bytes(raw)
            stderr.write_bytes(warning)
            return run("view", "--", tools / argv[0], *argv[1:], RTK_TEST_STATUS=status, **extra)

        def rewrite(command):
            event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(root),
                     "tool_input": {"command": command}}
            result = subprocess.run(
                [gate, "hook", "codex"], env=env, cwd=root,
                input=json.dumps(event), text=True, capture_output=True, check=True, timeout=15,
            )
            if result.stdout:
                return json.loads(result.stdout)["hookSpecificOutput"]["updatedInput"]["command"]

        def check_gate(argv, key):
            selected = run("hook", "view-key", "--", *argv)
            expected = (0, key) if key else (1, "")
            assert (selected.returncode, selected.stdout.decode().strip()) == expected, (argv, selected)
            assert bool(rewrite(shlex.join(argv))) == bool(key), argv

        # A misspelled option must not dispatch a program with the same name.
        flag = tools / "--unknown-view-flag"
        flag.write_text('#!/bin/sh\nprintf ran\n')
        flag.chmod(0o700)
        for command in (["view"], ["hook", "view-key"]):
            rejected = run(*command, flag.name, PATH=str(tools))
            assert rejected.returncode == 2 and not rejected.stdout, rejected
        explicit = run("view", "--", flag.name, PATH=str(tools))
        assert (explicit.returncode, explicit.stdout) == (0, b"ran"), explicit

        config = Path(env["XDG_CONFIG_HOME"]) / "rtk/filters.toml"
        user_install = os.environ.get("RTK_TEST_USER_INSTALL") == "1"
        if user_install:
            install_user_filters(config, env)
        elif os.environ.get("RTK_TEST_SYSTEM_FILTERS") != "1":
            config.parent.mkdir(parents=True)
            config.write_bytes(Path(__file__).with_name("filters.toml").read_bytes())
            assert run("trust", "--yes").returncode == 0

        for argv in (
            ["gh", "api", "GraphQL"], ["gh", "api", "repos/a/b", "-X", "POST"],
            ["go", "test", "-json", "./..."], ["journalctl", "--no-pager", "-f"],
            ["go", "test", "-race", "./...", "-exec", "true"],
            ["journalctl", "--no-pager", "-n", "40", "--follow"],
            ["rg", "--files", "-0"], ["find", ".", "-type", "f", "-delete"],
            ["git", "diff", "--name-only", "-z", "HEAD"],
            ["rg", "--files", "missing"], ["git", "status", "--porcelain"],
            ["journalctl", "--no-pager"], ["journalctl", "-b"], ["journalctl", "-n", "40"],
            ["journalctl", "--since", "now --no-pager -n 40"],
            ["journalctl", "--no-pager -n 40"], ["journalctl", "--no-pager", "--lines=0"],
            ["rg", "--files", "roles files"], ["git", "ls-files", "--", "roles files"],
            ["rg", "-n", "-g", "*.py"], ["rg", "-n", "word", "--json"],
            ["rg", "-n", "word", "--pre", "tool"], ["rg", "-n", "word", "-g"],
            ["rg", "-n", "word", "calls"], ["rg", "-n", "word", "--glob=--pre"],
            ["rg", "-i", "word"], ["rg", "-ni", "word", "-m", "-1"],
            ["rg", "-n", "-M0", "word"], ["rg", "-in", "word", "--max-count=1x"],
            ["rg", "-n", "-i", "word", "--pre", "tool"], ["rg", "-ni", "word", "--json"],
            ["git", "grep", "-n", "-e"], ["git", "grep", "-n", "word", "HEAD", "main"],
            ["git", "grep", "-n", "--textconv", "word"], ["git", "grep", "-i", "word"],
            ["git", "grep", "-n", "word", "--open-files-in-pager"], ["git", "grep", "-n word"],
            ["nl", "-ba", "project"], ["nl", "-ba", "-"], ["nl", "-ba", "source", "file"],
            ["cat", "-n", "project"], ["cat", "-n", "-"], ["cat", "-n", "source", "file"],
            ["cat", "-n", "missing"], ["cat", "-n source file"], ["cat", "-n", "--help"],
            ["go", "test", "-race ./..."],
        ):
            check_gate(argv, None)
        for key in policy:
            argv = shlex.split(EXAMPLES.get(key, key))
            tool = tools / argv[0]
            if not tool.exists():
                tool.write_text(TOOL)
                tool.chmod(0o700)
            check_gate(argv, key)
            raw = payload(argv)
            view = invoke(argv, raw)
            assert (view.returncode, view.stderr) == (0, b""), (key, view)
            assert len(view.stdout) < len(raw), (key, len(raw), len(view.stdout))

        gain = json.loads(run("gain", "--all", "--format", "json").stdout)["summary"]
        assert gain["total_commands"] == len(policy) and gain["total_saved"] > 0, gain
        assert calls.stat().st_size == len(policy), "some commands ran more than once"

        # Only the manual flag can select timestamp grouping or accept a BOM.
        marked = GH_LOG.replace(b"\t2026", b"\t\xef\xbb\xbf2026", 1)
        assert invoke(["gh", "run", "view", "123", "--log"], marked).stdout == marked
        path = f"{tools}:{env['PATH']}"
        log_args = ["gh", "run", "view", "123", "-R", "org/project", "--log-failed"]

        def actions(argv, status="0", warning=b"", **extra):
            stdout.write_bytes(marked)
            stderr.write_bytes(warning)
            before = calls.stat().st_size
            result = run("view", "--actions-log", "--", *argv, PATH=path,
                         RTK_TEST_ARGV=json.dumps(argv[1:]), RTK_TEST_STATUS=status, **extra)
            assert calls.stat().st_size == before + 1
            return result

        for argv in (
            log_args,
            ["gh", "run", "view", "--job", "42", "--log"],
            ["gh", "run", "view", "123", "--repo", "org/project", "--job", "42", "--log"],
        ):
            check_gate(argv, None)
            result = actions(argv)
            assert (result.returncode, result.stderr) == (0, b""), result
            assert b"04:05:" in result.stdout and restore_groups(result.stdout) == marked
        for disabled in ("RTK_DISABLED", "RTK_NO_TOML"):
            assert actions(log_args, **{disabled: "1"}).stdout == marked
        failed = actions(log_args, "8")
        assert (failed.returncode, failed.stdout) == (8, marked)
        warning = actions(log_args, warning=b"diagnostic\n")
        assert (warning.stdout, warning.stderr) == (marked, b"diagnostic\n")
        before = calls.stat().st_size
        for args in (
            ["git", "run", "view", "123", "--log"], ["gh", "run", "rerun", "123", "--log"],
            ["gh", "run", "view", "--log"], ["gh", "run", "view", "0", "--log"],
            [*log_args, "--web"], [*log_args[:-1], "--json", "jobs", "--log"],
            [*log_args[:-1], "--repo", "a/b", "--log"], [*log_args[:-1], "--job", "-1", "--log"],
            [*log_args[:-1], "--job 42", "--log"], [*log_args[:5], "x/y/z", "--log"],
        ):
            result = run("view", "--actions-log", "--", *args, PATH=path, RTK_TEST_STATUS="0")
            assert result.returncode != 0 and not result.stdout, args
        for options in (["--head", "2"], ["--sed", "1,2p"], ["--pipefail=true"]):
            assert run("view", "--actions-log", *options, "--", *log_args, PATH=path).returncode == 2
        assert calls.stat().st_size == before, "invalid Actions view launched a child"

        for argv, key in (
            (["rg", "-n", "word", "project"], "rg -n <search-options>"),
            (["rg", "-in", "--hidden", "-g*.py", "word", "-M120", "project"], "rg -n <search-options>"),
            (["rg", "-ni", "-m", "3", "--max-columns=50", "word"], "rg -n <search-options>"),
            (["rg", "-i", "-n", "--max-count=4", "word"], "rg -n <search-options>"),
            (["git", "grep", "-n", "-e", "two words", "-e", "other", "--", "*.py"],
             "git grep <numbered-search>"),
            (["rg", "-n", r"\bfoo\s+(bar|baz)$"], "rg -n <search-options>"),
            (["rg", "-n", "-g", "*.py", "two words", "a", "b", "--iglob=!test *"], "rg -n <search-options>"),
            (["git", "diff", "--name-only", "HEAD~1"], "git diff --name-only <revisions-and-paths>"),
            (["go", "test", "-race", "-count=1", "./..."], "go test <test-options>"),
            (["go", "test", "-run", "^(TestOne|TestTwo)$", "./pkg"], "go test <test-options>"),
            (["journalctl", "--user", "-u", "example.service", "--no-pager", "--lines=40"],
             "journalctl <tail-options>"),
            (["journalctl", "-b", "--no-pager", "-n", "40", "--grep=GPU reset|i915"],
             "journalctl <tail-options>"),
            (["rg", "--files"], "rg --files <file-options>"),
            (["rg", "--files", "project", "--glob=!*.lock", "--max-depth", "3"],
             "rg --files <file-options>"),
        ):
            check_gate(argv, key)
        assert invoke(["journalctl", "-b"], JOURNAL).stdout == JOURNAL
        tiny = b"".join(f"configuration/file{n}.go\n".encode() for n in range(4))
        (root / "configuration").mkdir()
        assert invoke(["rg", "--files", "configuration"], tiny).stdout == tiny
        listing = (b"./long directory/nested/one.py\n" * 22 + b"./other directory/two.py\n" * 24)
        paths = invoke(["rg", "--files", "."], listing).stdout
        assert paths == (
            b"Prepend each directory to the indented names.\n"
            b"./long directory/nested/\n" + b" one.py\n" * 22
            + b"./other directory/\n" + b" two.py\n" * 24
        )
        assert invoke(["rg", "--files", "project"], GIT_PATHS).stdout.startswith(
            b"Prefix on every following line: " + ROOT_PATH
        )
        search = ["rg", "-n", "text", "project"]
        first = (ROOT_PATH + b"some file.txt:33:exact  text:77:\n") * 12
        second = (ROOT_PATH + b"other.txt:17:another text\n") * 8
        grouped = invoke(search, first + second + first).stdout
        assert grouped.count(b"some file.txt:") == 2 and grouped.count(b"other.txt:") == 1, grouped
        assert restore_search(grouped) == first + second + first
        mixed = first + b"other/file:5:\n" + second + first
        compact = invoke(search, mixed).stdout
        assert compact.startswith(b"File headings ") and restore_search(compact) == mixed
        siblings = b"".join(ROOT_PATH + f"item{n}:3:text\n".encode() for n in range(20))
        compact = invoke(search, siblings).stdout
        assert compact.startswith(b"Prefix on ") and restore_search(compact) == siblings
        for bad in (b"unrecognized\n", b"a:b:1:ambiguous\n", b"no newline", b"bad:\xff\n"):
            assert invoke(search, first + bad).stdout == first + bad
        assert restore_search(invoke(["rg", "-n", "-i", "text", "-m3"], first).stdout) == first
        # This grouping saves more than 64 bytes, but only 8% of the input.
        marginal = (b"abcdefghij:5:" + b"x" * 72 + b"\n") * 16
        assert restore_search(invoke(search, marginal).stdout) == marginal
        assert invoke(["rg", "-ni", "text"], marginal).stdout == marginal
        grep = ["git", "grep", "-in", "-E", "word", "HEAD", "--", "project"]
        assert restore_groups(invoke(grep, GREP).stdout) == GREP
        for bad in (b"other:file:2:match\n", b"HEAD:a:b:1:ambiguous\n", b"HEAD:x-5-context\n"):
            assert invoke(grep, GREP + bad).stdout == GREP + bad
        for numbered in (["nl", "-ba", "source file"], ["cat", "-n", "source file"]):
            unpadded = invoke(numbered, NUMBERED).stdout
            assert unpadded == b"".join(line.lstrip(b" ") for line in NUMBERED.splitlines(keepends=True))
            for bad in (b"     2 missing tab\n", b"     0\ttext\n", b"1\ttext\n", b"     1\tno newline"):
                assert invoke(numbered, NUMBERED + bad).stdout == NUMBERED + bad

        # Execute the actual Bash rewrite with a fixture rg and the system
        # head. The count applies to raw matches, never to RTK headings.
        original = "rg -n 'text|$(touch unexpected)' -g '*.py' project | head -n 16"
        updated = rewrite(original)
        assert updated and not rewrite(original + " | cat")
        assert not rewrite("rg --files . | rg text")
        assert not rewrite("nl -ba 'source file' | sed -n '1,2p;3,4p'")
        assert not rewrite("nl -ba 'source file' | sed -n '1,3w unexpected'")
        assert not rewrite("rg -n text project | sed -n '1,5p'")
        assert run("hook", "view-key", "--sed", "1,5p", "--", *search).returncode == 1
        for options in (["--sed", "1,3e id"], ["--sed", "3,2p"], ["--head", "2", "--sed", "1,2p"]):
            assert run("view", *options, "--", "/usr/bin/sed", tools / "nl", "-ba", "source file").returncode == 2
        assert run("hook", "view-key", "--head", "--", "git", "status").returncode == 1
        stdout.write_bytes(first + second)
        expected = b"".join((first + second).splitlines(keepends=True)[:16])

        def shell(command, code="0", warning=b""):
            stderr.write_bytes(warning)
            before = calls.stat().st_size
            result = subprocess.run(
                ["bash", "-c", command], cwd=root, capture_output=True, timeout=15, check=False,
                env={**env, "PATH": f"{tools}:{env['PATH']}", "RTK_TEST_STATUS": code},
            )
            assert calls.stat().st_size == before + 1 and not (root / "unexpected").exists()
            return result

        limited = shell(updated)
        assert (limited.returncode, limited.stderr, restore_search(limited.stdout)) == (0, b"", expected)
        assert shell(updated, "7").returncode == 0
        failed = shell("set -o pipefail; " + updated, "7")
        assert (failed.returncode, failed.stdout) == (7, expected)
        warning = shell(updated, warning=b"diagnostic\n")
        assert (warning.stdout, warning.stderr) == (expected, b"diagnostic\n")
        assert shell("head() { /usr/bin/cat; }; " + updated).stdout == first + second

        for command, raw in (
            ("rg -ni -m3 'text' project", first + second),
            ("git grep -nE 'one|two' HEAD -- project", GREP),
            ("rg --files project", GIT_PATHS),
            ("rg --files --hidden -g '*.py' project", GIT_PATHS),
        ):
            stdout.write_bytes(raw)
            limited = rewrite(command + " | head -12")
            assert limited, command
            expected = b"".join(raw.splitlines(keepends=True)[:12])
            result = shell(limited)
            assert result.returncode == 0 and not result.stderr
            if command.startswith("rg --files"):
                heading = b"Prefix on every following line: " + ROOT_PATH + b"\n"
                assert result.stdout == heading + expected.replace(ROOT_PATH, b"")
            else:
                assert restore_search(result.stdout) == expected
            failed = shell("set -o pipefail; " + limited, "7")
            assert (failed.returncode, failed.stdout) == (7, expected)
            warning = shell(limited, warning=b"diagnostic\n")
            assert (warning.stdout, warning.stderr) == (expected, b"diagnostic\n")

        stdout.write_bytes(NUMBERED)
        rows = NUMBERED.splitlines(keepends=True)
        for numbered in ("nl -ba", "cat -n"):
            for selector, selected in (("head -n 25", rows[:25]), ("sed -n '7,38p'", rows[6:38])):
                updated = rewrite(f"{numbered} 'source file' | {selector}")
                assert updated
                raw = b"".join(selected)
                compact = b"".join(row.lstrip(b" ") for row in selected)
                result = shell(updated)
                assert (result.returncode, result.stdout, result.stderr) == (0, compact, b"")
                assert shell("export RTK_DISABLED=1; " + updated).stdout == raw
                assert shell(selector.split()[0] + "() { /usr/bin/cat; }; " + updated).stdout == NUMBERED
                failed = shell("set -o pipefail; " + updated, "7")
                assert (failed.returncode, failed.stdout) == (7, raw)
                assert shell(updated, "7").returncode == 0
                warning = shell(updated, warning=b"diagnostic\n")
                assert (warning.stdout, warning.stderr) == (raw, b"diagnostic\n")
        # A quoted pipe and shell syntax in a filename stay in a single argument.
        unusual = "a | $(touch unexpected)"
        (root / unusual).touch()
        for numbered in ("nl -ba", "cat -n"):
            assert shell(rewrite(f"{numbered} '{unusual}' | sed -n '2,2p'")).stdout == rows[1]

        # Merged output must retain the kernel's write order. For separate
        # pipes, a diagnostic must release the pending stdout before exit.
        stdout.write_bytes(b"first")
        stderr.write_bytes(b"second")
        command = [RTK, "view", "--", tools / "go", "test"]
        io_env = {**env, "RTK_TEST_STATUS": "7", "RTK_TEST_TAIL": "1"}
        merged = subprocess.run(command, env=io_env, cwd=root, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=15, check=False)
        assert (merged.returncode, merged.stdout) == (7, b"firstsecondthird"), merged
        with subprocess.Popen(command, env={**io_env, "RTK_TEST_WAIT": "1"}, cwd=root,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                for pipe, expected in ((proc.stderr, b"second"), (proc.stdout, b"first")):
                    assert select.select([pipe], [], [], 5)[0], "buffered until child exit"
                    assert os.read(pipe.fileno(), 16) == expected
                assert proc.communicate(b"x", timeout=5) == (b"third", b"")
                assert proc.returncode == 7
            finally:
                if proc.poll() is None:
                    proc.kill()
        packages = ["go", "test", "-race", "./..."]
        for raw, status, diagnostic in (
            (GO_RESULTS + b"FAIL\texample.com/large-tree/failing\n", "1", b""),
            (GO_RESULTS, "0", b"race detector diagnostic\n"),
            (GO_RESULTS + b"additional format\n", "0", b""),
        ):
            result = invoke(packages, raw, diagnostic, status)
            assert (result.returncode, result.stdout, result.stderr) == (int(status), raw, diagnostic)
        for code, warning in (("8", b""), ("0", b"warning\xff\n")):
            view = invoke(["git", "status"], GIT_STATUS, warning, code)
            assert (view.returncode, view.stdout, view.stderr) == (int(code), GIT_STATUS, warning)
        view = invoke(["git", "status"], GIT_STATUS, status="signal")
        assert (view.returncode, view.stdout, view.stderr) == (-signal.SIGTERM, GIT_STATUS, b"")
        view = invoke(["git", "status"], GIT_STATUS, RTK_DISABLED="1")
        assert (view.returncode, view.stdout) == (0, GIT_STATUS)
        oversized = b"x" * (2 * 1024 * 1024 + 8)
        view = invoke(["git", "status"], oversized, b"y" * 100_000)
        assert (view.returncode, view.stdout, view.stderr) == (0, oversized, b"y" * 100_000)
        for delta in (-1, 0, 1):
            raw = b"[0" + b" " * (2 * 1024 * 1024 - 3 + delta) + b"]"
            assert invoke(["gh", "api", "repo"], raw).stdout == (raw if delta > 0 else b"[0]")
        no_toml = invoke(["git", "status"], GIT_STATUS, RTK_NO_TOML="1")
        assert (no_toml.returncode, no_toml.stdout) == (0, GIT_STATUS)
        if user_install:
            # A user edit invalidates trust. CI supplies no system fallback.
            bundled = config.read_bytes()
            config.write_bytes(bundled + b"\n# local edit\n")
            edited = invoke(["git", "status"], GIT_STATUS)
            assert (edited.returncode, edited.stdout) == (0, GIT_STATUS)
            config.write_bytes(bundled)

        # The same binary can pick a new rule and new parameters from normal
        # project-local TOML. An edited file needs fresh trust.
        fixture_tool = tools / "fixture-view"
        fixture_tool.write_text(TOOL)
        fixture_tool.chmod(0o700)
        project = root / ".rtk/filters.toml"
        project.parent.mkdir()
        project.write_text(PROJECT_RULE)
        raw = b"decorative first line\ndecorative second line\nimportant detail\n"
        assert invoke(["fixture-view", "inspect"], raw).stdout == raw
        assert run("trust", "--yes").returncode == 0
        verified = run("verify", "--filter", "reconfigurable")
        assert verified.returncode == 0 and b"1/1 tests passed" in verified.stdout, verified
        assert run("hook", "view-key", "--", "fixture-view", "inspect").stdout == b"reconfigurable\n"
        assert invoke(["fixture-view", "inspect"], raw).stdout == b"decorative second line\nimportant detail\n"
        ordinary = run(fixture_tool, "inspect", RTK_TEST_STATUS="0")
        assert ordinary.returncode == 0 and ordinary.stdout == b"decorative second line\nimportant detail\n"
        project.write_text(PROJECT_RULE.replace('lines = ["decorative first line"]', 'lines = ["decorative second line"]'))
        assert invoke(["fixture-view", "inspect"], raw).stdout == raw
        assert run("trust", "--yes").returncode == 0
        assert invoke(["fixture-view", "inspect"], raw).stdout == b"decorative first line\nimportant detail\n"
        print(f"{len(policy)} native command forms tracked in rtk gain. Saved {gain['total_saved']} estimated tokens.")


if __name__ == "__main__":
    main()
