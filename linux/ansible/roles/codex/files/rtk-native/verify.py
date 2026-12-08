"""Check the real RTK binary, with fixture tool executables and a scratch history."""

import importlib.util
import json
import os
from pathlib import Path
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
        assert configure.configure_filters(Path(env["HOME"]), Path(__file__).with_name("filters.toml"), legacy)


# Each symbolic entry gets one concrete argv. Literal entries use their own argv.
EXAMPLES = {
    "gh pr checks <number>": "gh pr checks 123",
    "gh run view <number> --log": "gh run view 123 --log",
    "gh run view <number> --log-failed": "gh run view 123 --log-failed",
    "rg --files <directory>": "rg --files project/components/generated",
    "rg -l <word> <directory>": "rg -l word project/components/generated",
    "rg -n <word> <directory>": "rg -n word project/components/generated",
    "grep -Rn <word> <directory>": "grep -Rn word project/components/generated",
    "find <directory> -type f": "find project/components/generated -type f",
    "gh api <endpoint>": "gh api repos/owner/project",
    "gh api <endpoint> --paginate --slurp": "gh api repos/owner/project --paginate --slurp",
    "glab api <endpoint>": "glab api projects/123",
    "journalctl --no-pager -n <number>": "journalctl --no-pager -n 40",
    "rg --files <file-options>": "rg --files --hidden -g '!*.lock' project/components/generated",
    "rg -l <pattern> <directory>": "rg -l 'word|term' project/components/generated",
    "rg -n <pattern> <directory>": "rg -n 'word|term' project/components/generated",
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
PRETTY = b'{\n        "note"  : "exact  spaces",\n        "number" : 9007199254740993123\n}\n'
GO_RESULTS = b"".join(f"ok\texample.com/large-tree/components/subsystem/pkg{n:02}\t0.002s\n".encode()
                      for n in range(10))
JOURNAL = b"Dec 07 12:34:56 lab service[111]: result accepted\n" * 10

# It executes exactly once and only replays bytes from the fixture directory.
TOOL = """#!/usr/bin/env python3
import os
from pathlib import Path
import shlex
import signal
import sys
Path(os.environ["RTK_TEST_CALLS"]).open("ab").write(b"x")
sys.stdout.buffer.write(Path(os.environ["RTK_TEST_OUT"]).read_bytes())
sys.stdout.buffer.flush()
sys.stderr.buffer.write(Path(os.environ["RTK_TEST_ERR"]).read_bytes())
sys.stderr.buffer.flush()
if os.environ["RTK_TEST_STATUS"] == "signal":
    os.kill(os.getpid(), signal.SIGTERM)
sys.exit(int(os.environ["RTK_TEST_STATUS"]))
"""


def payload(argv):
    program, *args = argv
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

[filters.reconfigurable.view.operation]
kind = "strip-exact-lines"
lines = ["decorative first line"]

[[tests.reconfigurable]]
name = "drop the configured whole line"
input = "decorative first line\\nimportant detail\\n"
expected = "important detail"

"""


def main():
    policy = json.loads((FILES / "rtk-allowlist.json").read_text())
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        directory = root / ROOT_PATH.decode()
        directory.mkdir(parents=True)
        tools = root / "tools"
        tools.mkdir()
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
        ):
            assert run("hook", "view-key", "--", *argv).returncode == 1, argv
        for key in policy:
            argv = shlex.split(EXAMPLES.get(key, key))
            tool = tools / argv[0]
            if not tool.exists():
                tool.write_text(TOOL)
                tool.chmod(0o700)
            selected = run("hook", "view-key", "--", *argv)
            assert (selected.returncode, selected.stdout.decode().strip()) == (0, key), (key, selected)
            raw = payload(argv)
            view = invoke(argv, raw)
            assert (view.returncode, view.stderr) == (0, b""), (key, view)
            assert len(view.stdout) < len(raw), (key, len(raw), len(view.stdout))

        gain = json.loads(run("gain", "--all", "--format", "json").stdout)["summary"]
        assert gain["total_commands"] == len(policy) and gain["total_saved"] > 0, gain
        assert calls.stat().st_size == len(policy), "some commands ran more than once"
        for argv, key in (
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
            selected = run("hook", "view-key", "--", *argv)
            assert (selected.returncode, selected.stdout.decode().strip()) == (0, key), selected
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
