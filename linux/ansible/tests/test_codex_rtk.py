"""Regression tests for the shipped RTK gate and persistent configuration."""
from contextlib import closing
from hashlib import sha256
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

FILES = Path(__file__).resolve().parents[1] / "roles/codex/files"
sys.path.insert(0, str(FILES))
spec = importlib.util.spec_from_file_location("configure_rtk", FILES / "configure-rtk.py")
configure = importlib.util.module_from_spec(spec)
spec.loader.exec_module(configure)


EXAMPLES = {
    "gh pr checks <number>": "gh pr checks 123",
    "gh run view <number> --log": "gh run view 123 --log",
    "gh run view <number> --log-failed": "gh run view 123 --log-failed",
    "rg --files <directory>": "rg --files src",
    "rg -l <word> <directory>": "rg -l word src",
    "grep -Rn <word> <directory>": "grep -Rn word src",
    "find <directory> -type f": "find src -type f",
    "gh api <endpoint>": "gh api repos/owner/project",
    "gh api <endpoint> --paginate --slurp": "gh api repos/owner/project --paginate --slurp",
    "glab api <endpoint>": "glab api projects/123",
    "journalctl --no-pager -n <number>": "journalctl --no-pager -n 40",
    "rg --files <file-options>": "rg --files --hidden -g '!*.lock' src",
    "rg -l <pattern> <directory>": "rg -l 'word|term' src",
    "rg -n <search-options>": r"rg -n '\bword\s+term|two words' -g '*.py' 'some folder' src",
    "git grep <numbered-search>": "git grep -n -E 'one|two' HEAD -- src",
    "nl -ba <file>": "nl -ba file",
    "cat -n <file>": "cat -n file",
    "git ls-files -- <directory>...": "git ls-files -- src docs",
    "git ls-tree -r --name-only <revision>": "git ls-tree -r --name-only master",
    "git ls-tree -r --name-only <revision> <directory>...": "git ls-tree -r --name-only HEAD src docs",
    "git diff --name-only <revisions-and-paths>": "git diff --name-only master HEAD -- src",
    "find <directory> -maxdepth <depth> -type f": "find src -maxdepth 2 -type f",
    "find <directory> -name <glob> -type f": "find src -name '*.txt' -type f",
    "find <directory> -type f -name <glob>": "find src -type f -name '*.txt'",
    "go test <test-options>": "go test -race ./...",
    "journalctl <tail-options>": "journalctl -b -k --since '3 minutes ago' --no-pager -n 45 -g 'usb|Bluetooth' -o short-iso",
}


class Gate(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.script = self.root / "pretool-rtk.py"
        self.script.write_bytes((FILES / self.script.name).read_bytes())
        self.policy = self.root / "rtk-allowlist.json"
        self.policy.write_bytes((FILES / self.policy.name).read_bytes())
        self.binary = self.root / "rtk"
        rules = json.loads(self.policy.read_text())
        keys = {EXAMPLES.get(key, key): key for key in rules}
        keys = {" ".join(shlex.split(command)): key for command, key in keys.items()}
        keys["rg --files ."] = "rg --files <directory>"
        self.binary.write_text(
            "#!/usr/bin/python3 -S\n"
            "import os, sys\n"
            f"keys = {keys!r}\n"
            "open(__file__ + '.called', 'a').close()\n"
            "if sys.argv[1:4] == ['hook', 'view-key', '--head']: sys.argv.pop(3)\n"
            "if sys.argv[1:4] == ['hook', 'view-key', '--sed']: del sys.argv[3:5]\n"
            "if sys.argv[1:4] == ['hook', 'view-key', '--']:\n"
            "    if os.environ.get('FIXTURE_LEGACY_RTK') == '1': sys.exit(2)\n"
            "    args = sys.argv[4:]\n"
            "    key = os.environ.get('FIXTURE_VIEW_KEY') or keys.get(' '.join(args))\n"
            "    if key is None: sys.exit(1)\n"
            "    if '<directory>' in key and not os.path.isdir('src' if 'src' in args else '.'): sys.exit(1)\n"
            "    print(key)\n"
            "elif sys.argv[1:3] == ['view', '--']:\n"
            "    os.execv(sys.argv[3], sys.argv[3:])\n"
            "else: sys.exit(2)\n"
        )
        self.binary.chmod(0o700)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "src").mkdir()
        (self.project / "file").touch()

    def invoke(self, command, *, tool="Bash", raw=False, legacy=False, **tool_input):
        data = {
            "cwd": str(self.project),
            "hook_event_name": "PreToolUse",
            "tool_name": tool,
            "tool_input": {"command": command, "description": "Fixture", **tool_input},
        }
        # Exercise main and its fail-open handling without starting another
        # interpreter for every case. The installed gate test covers exec.
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.dict(os.environ, {"FIXTURE_LEGACY_RTK": "1" if legacy else "0"}),
            patch.multiple(sys, argv=[str(self.script), str(self.binary)],
                           stdin=io.StringIO(json.dumps(data)), stdout=stdout, stderr=stderr),
        ):
            runpy.run_path(str(self.script), run_name="__main__")
        self.assertEqual(stderr.getvalue(), "")
        if not stdout.getvalue():
            return None
        output = json.loads(stdout.getvalue())["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PreToolUse")
        self.assertEqual(output["permissionDecision"], "allow")
        self.assertEqual(output["updatedInput"]["description"], "Fixture")
        updated = output["updatedInput"]["command"]
        return updated if raw else shlex.split(updated)

    def test_every_default_rule_routes_to_the_conservative_view(self):
        bin_dir = self.root / "fixture-bin"
        bin_dir.mkdir()
        env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "RTK_DISABLED": "0"}
        for policy in json.loads(self.policy.read_text()):
            command = EXAMPLES.get(policy, policy)
            program, *args = shlex.split(command)
            tool_path = bin_dir / program
            tool_path.write_text("#!/bin/sh\nfor arg do printf '%s\\0' \"$arg\"; done\n")
            tool_path.chmod(0o700)
            with self.subTest(command=command):
                updated = self.invoke(command, raw=True)
                self.assertIn(str(self.binary), shlex.split(updated))
                self.assertIn("view", shlex.split(updated))
                executed = subprocess.run(
                    ["bash", "-c", updated], cwd=self.project, env=env,
                    capture_output=True, check=True, timeout=5,
                )
                self.assertEqual(executed.stdout, b"".join(os.fsencode(arg) + b"\0" for arg in args))
                self.assertEqual(executed.stderr, b"")
        self.assertIn("view", self.invoke("rg --files ."))

    @patch.dict(os.environ, {"FIXTURE_VIEW_KEY": "rg -n <search-options>"})
    def test_search_only_accepts_static_arguments_and_globs(self):
        (self.project / "a b").mkdir()
        for command in (
            "rg -n word", "rg -n word src", "rg -n 'two words' 'a b'",
            r"rg -n -g '*.py' '\bfoo\s+(bar|baz)$' src 'a b' --glob='!test *'",
            r"rg -n 'точное совпадение' -g '*.rs' --iglob 'foo/*' src",
            "rg -in --hidden -g'*.py' -m 8 word src", "rg -ni word --max-count=4 -M100",
            "rg -i -n word -m2 --max-columns 150", "rg -n -i word -g'!*.go' | head -20",
        ):
            with self.subTest(command=command):
                self.assertIn("view", self.invoke(command))
        for command in (
            "rg -n", "rg -n '' src", "rg -n word file", "rg -n word missing", "rg -n -g '*.py'",
            "rg -n word --pre tool", "rg -n word --json", "rg -n -e word", "rg -n word -g",
            "rg -n word -g '--hidden'", "rg -n word -g *.py", "rg -n word --glob=",
            "rg -n '\t' src", "rg -n word | tail", "rg -n word $(pwd)", 'rg -n "$var" src',
            "rg -n foo ~/src", "rg -n foo -g '*.py' && echo extra", "rg -n foo src >out",
            "rg -i word", "rg -in word file", "rg -n -m 0 word", "rg -n word --max-columns -1",
            "rg -n word -m3x", "rg -n word --hidden --pre tool", "rg -ni word --context=3",
            "rg -n word -g'--bad'", "rg -n word -M", "rg -in -g '*.py' --hidden",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.invoke(command))

    def test_early_rejection_skips_native_lookup_but_checks_the_returned_key(self):
        called = self.binary.with_suffix(".called")
        for command in ("cat file", "git status --short --branch", "rg -n foo --pre tool", "journalctl -b"):
            self.assertIsNone(self.invoke(command))
            self.assertFalse(called.exists(), command)
        with patch.dict(os.environ, {"FIXTURE_VIEW_KEY": "git status"}):
            self.assertIsNone(self.invoke("gh pr checks 123"))
        self.assertTrue(called.exists())

    @patch.dict(os.environ, {"FIXTURE_VIEW_KEY": "rg -n <search-options>"})
    def test_search_only_supports_static_head(self):
        for suffix, lines in ((" | head", 10), ("|head -15", 15), (" | head -n 19", 19),
                              (" | head --lines=21", 21), (" | head -n7", 7)):
            command = "rg -n 'a|b' -g '*.py' src" + suffix
            self.assertIn(f"--head {lines} ", self.invoke(command, raw=True))
            self.assertIsNone(self.invoke(command, legacy=True))
        for suffix in (" | head -n 0", " | head -n -2", " | head -c 10", " | head -n $N",
                       " | head -n 2 file", " | head | cat", " | head && true", " || head",
                       " | head > out", " | head 2>&1", " | head -n 2\n", " | head $(echo 1)"):
            self.assertIsNone(self.invoke("rg -n x src" + suffix), suffix)
        self.policy.write_text('["rg --files <directory>"]')
        self.assertIsNone(self.invoke("rg -n x src | head"))

    @patch.dict(os.environ, {"FIXTURE_VIEW_KEY": "git grep <numbered-search>"})
    def test_numbered_git_grep(self):
        for command in (
            "git grep -nE 'a|b' HEAD~1 -- src | head -10",
            "git grep -in -e one -e 'two words' -- '*.py'", "git grep -n -F literal",
        ):
            self.assertIn("view", self.invoke(command), command)
        for command in (
            "git grep -i word", "git grep -n -e", "git grep -n word HEAD main -- src",
            "git grep -n --textconv word", "git grep -n word --open-files-in-pager",
            "git grep -n -C 1 word", "git grep -n word | tail", "git grep -n word -- -x",
            "git grep -n word -- 'dir' | head -10 | cat", "git grep '-n word' HEAD",
        ):
            self.assertIsNone(self.invoke(command), command)

    def test_listing_head_and_numbered_file_are_separate_permissions(self):
        for command in ("rg --files src | head", "rg --files --hidden -g '!*.lock' src | head -5"):
            self.assertIn("--head", self.invoke(command), command)
        self.policy.write_text('["nl -ba <file>"]')
        self.assertIsNone(self.invoke("rg --files src | head"))
        with patch.dict(os.environ, {"FIXTURE_VIEW_KEY": "nl -ba <file>"}):
            self.assertIn("view", self.invoke("nl -ba file"))
            for command in ("nl -ba src", "nl -ba -", "nl -ba missing", "nl -ba file file",
                            "nl -ba --help", "nl -ba src | head", "nl -ba missing | sed -n '1,2p'"):
                self.assertIsNone(self.invoke(command), command)

    @patch.dict(os.environ, {"FIXTURE_VIEW_KEY": "cat -n <file>"})
    def test_numbered_cat_requires_one_regular_file_and_its_own_permission(self):
        (self.project / "a | b").touch()
        os.mkfifo(self.project / "pipe")
        self.assertIn("view", self.invoke("cat -n 'a | b' | head"))
        for command in (
            "cat file", "cat -n", "cat -n -", "cat -n --help", "cat -n -- file", "cat -b file",
            "cat -n src", "cat -n pipe", "cat -n missing", "cat -n file file", "cat '-n file'",
            "cat -n src | head", "cat -n missing | sed -n '1,2p'", "cat -n file > out",
        ):
            self.assertIsNone(self.invoke(command), command)
        self.policy.write_text('["nl -ba <file>"]')
        for command in ("cat -n file", "cat -n file | head", "cat -n file | sed -n '1,2p'"):
            self.assertIsNone(self.invoke(command), command)

    def test_numbered_file_only_accepts_static_line_selectors(self):
        for suffix, option in (
            (" | head", "--head 10"), ("|head -n 25", "--head 25"),
            (" | sed -n '12,30p'", "--sed 12,30p"), ("|sed -n '3,3p'", "--sed 3,3p"),
        ):
            for prefix in ("nl -ba file", "cat -n file"):
                original = prefix + suffix
                self.assertIn(option, self.invoke(original, raw=True))
                self.assertIsNone(self.invoke(original, legacy=True))
                self.assertIsNone(self.invoke(original, tty=True))
        for suffix in (
            "head -n 0", "head -c 10", "sed -n '0,5p'", "sed -n '8,2p'", "sed -n '1,02p'",
            "sed -n '1,3p;4,6p'", "sed -n '1,2w out'", "sed -n '1,2p' file", "sed -n '1,$p'",
            "sed -n '1,2e id'", "sed -n '1,2p' | head", "sed -n '1,2p' > out", "sed -n 1,2p",
            "sed -n '1,2p' && true", "sed -n '1,2p'\n", 'sed -n "$range"', "tail -5",
        ):
            self.assertIsNone(self.invoke("nl -ba file | " + suffix), suffix)
            self.assertIsNone(self.invoke("cat -n file | " + suffix), suffix)
        self.assertIsNone(self.invoke("rg -n foo src | sed -n '1,5p'"))
        with patch.dict(os.environ, {"FIXTURE_VIEW_KEY": "rg -n <search-options>"}):
            self.assertIsNone(self.invoke("nl -ba file | sed -n '1,2p'"))
        self.policy.write_text('["rg --files <directory>"]')
        self.assertIsNone(self.invoke("nl -ba file | head"))
        self.assertIsNone(self.invoke("nl -ba file | sed -n '1,2p'"))

    def test_edited_policy_remains_an_allowlist(self):
        self.policy.write_text('["git status"]')
        self.assertIn("view", self.invoke("git status"))
        self.assertIsNone(self.invoke("gh pr checks 123"))
        self.assertIsNone(self.invoke("gh run view 123 --log"))

    def test_workdir_and_tty(self):
        directory = self.root / "other"
        directory.mkdir()
        self.assertIsNone(self.invoke("rg --files src", workdir=str(directory)))
        (directory / "src").mkdir()
        self.assertIn("view", self.invoke("rg --files src", workdir=str(directory)))
        self.assertIsNone(self.invoke("git status", tty=True))

    def test_shell_resolves_functions_and_hashed_executables(self):
        command = self.invoke("git status", raw=True)
        for setup, output, status in (
            ("git() { printf 'local function'; return 7; }", b"local function", 7),
            ("shopt -s expand_aliases\nalias git='printf alias'", b"alias", 0),
        ):
            with self.subTest(setup=setup):
                result = subprocess.run(["bash", "-c", setup + "\n" + command],
                                        capture_output=True, check=False, timeout=5)
                self.assertEqual((result.stdout, result.returncode), (output, status))

        tool = self.root / "test binary"
        tool.write_text("#!/bin/sh\nprintf '%s' \"$1\"\n")
        tool.chmod(0o700)
        result = subprocess.run(
            ["bash", "-c", f"hash -p {shlex.quote(str(tool))} git\n{command}"],
            capture_output=True, check=True, timeout=5,
        )
        self.assertEqual(result.stdout, b"status")

    def test_unapproved_or_unsafe_rewrites_leave_the_command_alone(self):
        for command in ("git push", "git status --porcelain", "git ls-tree -r --name-only main",
                        "gh pr checks 0", "gh pr checks 123 --json name",
                        "rg --files file", "rg --files absent",
                        "rg --files src | rg foo", "gh pr checks 123 && true",
                        'rg --files -g "$pattern"', "rg --files -g *.txt",
                        "rg -n 'two words' --json src", "grep -Rn word --", "find src -exec echo {}",
                        "gh api graphql", "gh api /graphql", "gh api repos/example -X POST",
                        "gh api repos/example --paginate", "gh api repos/example --include",
                        "gh api repos/example --jq .", "glab api projects/123 --paginate --slurp",
                        "gh run view 123 --log --exit-status", "gh run watch 123",
                        "go test -json ./...", "go test -v", "journalctl --no-pager -f",
                        "journalctl --no-pager -n 0", "RTK_DISABLED=1 git status"):
            with self.subTest(command=command):
                self.assertIsNone(self.invoke(command))
        self.assertIsNone(self.invoke("git status", tool="Read"))
        self.binary.unlink()
        self.assertIsNone(self.invoke("git status"))

    def test_filter_may_not_reuse_an_allowlist_key_for_unapproved_arguments(self):
        for command, key in (
            ("git push", "git status"),
            ("gh pr checks 123 --watch", "gh pr checks <number>"),
            ("rg --files --hidden", "rg --files <directory>"),
            ("rg --files -0", "rg --files <file-options>"),
            ("rg --files '--hidden src'", "rg --files <file-options>"),
            ("rg --files --pre /bin/sh", "rg --files <file-options>"),
            ("rg -n 'word|term src' --json", "rg -n <search-options>"),
            ("gh api GraphQL", "gh api <endpoint>"),
            ("go test -race ./... -exec true", "go test <test-options>"),
            ("go test -run -c ./...", "go test <test-options>"),
            ("journalctl --no-pager -n 40 -f", "journalctl <tail-options>"),
            ("journalctl -n 40", "journalctl <tail-options>"),
            ("journalctl --no-pager --since today", "journalctl <tail-options>"),
            ("find src -name 'x' -delete", "find <directory> -name <glob> -type f"),
            ("git diff --name-only -z HEAD", "git diff --name-only <revisions-and-paths>"),
        ):
            with self.subTest(command=command), patch.dict(os.environ, {"FIXTURE_VIEW_KEY": key}):
                self.assertIsNone(self.invoke(command))

    def test_missing_native_filter_leaves_an_explicit_command_alone(self):
        self.policy.write_text('["git diff --stat"]')
        self.assertIsNone(self.invoke("git diff --stat"))


    def test_stock_rtk_does_not_fall_back_to_its_builtin_filter(self):
        self.assertIsNone(self.invoke("git status", legacy=True))

    def test_custom_rule_uses_absolute_tool_path_and_requires_an_exact_match(self):
        tool = self.root / "git"
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o700)
        self.policy.write_text(json.dumps(["git status", {"command": "git status", "executable": str(tool)}]))
        self.assertEqual(self.invoke("git status"), [str(self.binary), str(tool), "status"])
        self.assertIsNone(self.invoke("git status --short"))
        self.assertIsNone(self.invoke("git status && true"))
        tool.chmod(0o600)
        self.assertIsNone(self.invoke("git status"))

    def test_installed_entry_point_calls_the_gate_and_user_binary(self):
        hooks = self.root / ".codex/hooks"
        gate = hooks / "gate/rtk"
        gate.parent.mkdir(parents=True)
        for source in (self.script, self.policy):
            shutil.copyfile(source, hooks / source.name)
        shutil.copyfile(FILES / "rtk-gate.sh", gate)
        gate.chmod(0o700)
        binary = self.root / ".local/bin/rtk"
        binary.parent.mkdir(parents=True)
        shutil.copyfile(self.binary, binary)
        binary.chmod(0o700)
        event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(self.project),
                 "tool_input": {"command": "git status"}}
        result = subprocess.run(
            [gate, "hook", "codex"], input=json.dumps(event), text=True, capture_output=True,
            check=True, timeout=5,
        )
        output = json.loads(result.stdout)["hookSpecificOutput"]["updatedInput"]
        self.assertIn(str(binary), shlex.split(output["command"]))
        self.assertIn("view", shlex.split(output["command"]))

    def test_invalid_policy_fails_open(self):
        self.policy.write_text("{ broken")
        self.assertIsNone(self.invoke("git status"))


class Configuration(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""})
        env.start()
        self.addCleanup(env.stop)
        self.rules = self.home / ".codex/hooks/rtk-allowlist.json"
        self.rules.parent.mkdir(parents=True)

    def install(self):
        return configure.configure_policy(
            self.home, FILES / "rtk-native/filters.toml", FILES / "rtk-filters.toml", FILES / "rtk-allowlist.json",
        )

    def test_installs_bundled_filters_and_trusts_only_their_digest(self):
        defaults = FILES / "rtk-native/filters.toml"
        legacy = FILES / "rtk-filters.toml"
        for existing in (False, True):
            root = self.home / ("legacy" if existing else "fresh")
            config, data = root / "config", root / "data"
            env = {"XDG_CONFIG_HOME": str(config), "XDG_DATA_HOME": str(data)}
            with self.subTest(legacy=existing), patch.dict(os.environ, env):
                path = config / "rtk/filters.toml"
                store = data / "rtk/trusted_filters.json"
                trusted = {}
                if existing:
                    path.parent.mkdir(parents=True)
                    path.write_bytes(legacy.read_bytes())
                    store.parent.mkdir(parents=True)
                    trusted["/other.toml"] = {"sha256": "a" * 64, "trusted_at": "2026-01-01T00:00:00Z"}
                    store.write_text(json.dumps({"version": 1, "trusted": trusted}))

                self.assertTrue(self.install())
                self.assertEqual(path.read_bytes(), defaults.read_bytes())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                original = store.read_bytes()
                trust = json.loads(original)
                installed = trust["trusted"].pop(str(path.resolve()))
                self.assertEqual(installed["sha256"], sha256(path.read_bytes()).hexdigest())
                self.assertEqual(trust["trusted"], trusted)
                self.assertFalse(self.install())
                self.assertEqual(store.read_bytes(), original)

                store.write_text(json.dumps(trust))
                untrusted = store.read_bytes()
                self.assertFalse(self.install())
                self.assertEqual(store.read_bytes(), untrusted)

    def test_preserves_local_filter_files_and_leaves_them_untrusted(self):
        legacy = FILES / "rtk-filters.toml"
        path = self.home / ".config/rtk/filters.toml"
        path.parent.mkdir(parents=True)
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""}):
            for content in (b"", legacy.read_bytes() + b"# local choice\n", b"[filters.local]\n"):
                with self.subTest(content=content):
                    path.write_bytes(content)
                    self.assertFalse(self.install())
                    self.assertEqual(path.read_bytes(), content)
            path.unlink()
            path.symlink_to(legacy)
            self.assertFalse(self.install())
            self.assertTrue(path.is_symlink())
        self.assertFalse((self.home / ".local/share/rtk/trusted_filters.json").exists())

    def test_policy_requires_exact_bytes_and_existing_trust(self):
        path = self.home / ".config/rtk/filters.toml"
        store = self.home / ".local/share/rtk/trusted_filters.json"
        previous = b"schema_version = 1\n# Previous bundled filters\n"
        old_digest = sha256(previous).hexdigest()
        desired = (FILES / "rtk-native/filters.toml").read_bytes()
        new_digest = sha256(desired).hexdigest()
        key = str(path)
        path.parent.mkdir(parents=True)
        store.parent.mkdir(parents=True)
        for original, digest, upgraded in (
            (previous, None, False), (previous, old_digest, True),
            (previous, new_digest, True), (desired, new_digest, True), (desired, None, False),
            (previous.replace(b"\n", b"\r\n"), old_digest, False),
            (previous + b"# edit\n", old_digest, False), (previous, "a" * 64, False),
        ):
            with self.subTest(digest=digest, original=original[:40]), \
                 patch.object(configure, "PREVIOUS_FILTERS_SHA256", {old_digest}):
                path.write_bytes(original)
                store.write_text(json.dumps({"version": 1, "trusted": (
                    {key: {"sha256": digest, "trusted_at": "2026-01-01T00:00:00Z"}} if digest else {}
                )}))
                self.rules.write_text(json.dumps(configure.LEGACY_ALLOWLIST))
                before = [p.read_bytes() for p in (path, store, self.rules)]
                self.assertEqual(self.install(), upgraded)
                if upgraded:
                    self.assertEqual(path.read_bytes(), desired)
                    self.assertEqual(self.rules.read_bytes(), (FILES / self.rules.name).read_bytes())
                    self.assertEqual(json.loads(store.read_bytes())["trusted"][key]["sha256"], new_digest)
                else:
                    self.assertEqual([p.read_bytes() for p in (path, store, self.rules)], before)
                self.assertFalse(self.install())

    def test_concurrent_untrust_stops_allowlist_update(self):
        path = self.home / ".config/rtk/filters.toml"
        store = self.home / ".local/share/rtk/trusted_filters.json"
        replace = configure.replace_snapshot

        def revoke_after_filters(target, desired, expected):
            replace(target, desired, expected)
            if target == path:
                store.write_text('{"version":1,"trusted":{}}')

        with (
            patch.object(configure, "replace_snapshot", side_effect=revoke_after_filters),
            self.assertRaisesRegex(ValueError, "changed during update"),
        ):
            self.install()
        self.assertFalse(self.install())
        self.assertFalse(self.rules.exists())
        self.assertEqual(json.loads(store.read_bytes())["trusted"], {})

    def test_crlf_change_during_replacement_aborts(self):
        path = self.home / ".config/rtk/filters.toml"
        path.parent.mkdir(parents=True)
        original = (FILES / "rtk-filters.toml").read_bytes()
        path.write_bytes(original)
        crlf = original.replace(b"\n", b"\r\n")
        replace = configure.replace_snapshot

        def edit_before_replace(target, desired, expected):
            if target == path:
                path.write_bytes(crlf)
            replace(target, desired, expected)

        with (
            patch.object(configure, "replace_snapshot", side_effect=edit_before_replace),
            self.assertRaisesRegex(ValueError, "changed during update"),
        ):
            self.install()
        self.assertEqual(path.read_bytes(), crlf)
        self.assertFalse(self.rules.exists())
        self.assertFalse(self.install())

    def test_allowlist_is_seeded_and_legacy_default_is_upgraded(self):
        path = self.rules
        defaults = FILES / path.name
        self.assertTrue(self.install())
        self.assertEqual(path.read_bytes(), defaults.read_bytes())
        self.assertFalse(self.install())
        path.write_text(json.dumps(configure.LEGACY_ALLOWLIST))
        self.assertTrue(self.install())
        self.assertEqual(path.read_bytes(), defaults.read_bytes())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_allowlist_preserves_user_choices(self):
        path = self.rules
        for value in ("[]", "{ malformed", '["git status"]',
                      '[{"command":"git status","executable":"/usr/bin/git"}]'):
            with self.subTest(value=value):
                path.write_text(value)
                self.assertFalse(self.install())
                self.assertEqual(path.read_text(), value)
                self.assertFalse((self.home / ".config/rtk/filters.toml").exists())
                self.assertFalse((self.home / ".local/share/rtk/trusted_filters.json").exists())

    def test_upgrades_previous_native_allowlist(self):
        path = self.rules
        defaults = FILES / path.name
        previous = ["git status", "go test ./..."]
        digest = sha256(json.dumps(previous, separators=(",", ":")).encode()).hexdigest()
        path.write_text(json.dumps(previous, indent=4))
        with patch.object(configure, "PREVIOUS_ALLOWLIST_SHA256", {digest}):
            self.assertTrue(self.install())
        self.assertEqual(path.read_bytes(), defaults.read_bytes())

    def test_migrates_history_once_and_keeps_user_toml(self):
        config = self.home / ".config/rtk/config.toml"
        config.parent.mkdir(parents=True)
        config.write_text('# local entry\n[display]\ncolors = false\n')
        data = self.home / ".local/share/rtk"
        data.mkdir(parents=True)
        with closing(sqlite3.connect(data / "history.db")) as db:
            db.execute("CREATE TABLE example (name TEXT)")
            db.execute("INSERT INTO example VALUES ('prior entry')")
            db.commit()
        changed, history = configure.configure_history(self.home)
        self.assertTrue(changed)
        self.assertEqual(history, data / "history")
        self.assertIn("# local entry", config.read_text())
        self.assertFalse(tomllib.loads(config.read_text())["display"]["colors"])
        with closing(sqlite3.connect(history / "history.db")) as db:
            self.assertEqual(db.execute("SELECT name FROM example").fetchone()[0], "prior entry")
            db.execute("INSERT INTO example VALUES ('new entry')")
            db.commit()
        self.assertEqual(configure.configure_history(self.home), (False, history))
        with closing(sqlite3.connect(history / "history.db")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM example").fetchone()[0], 2)

    def test_existing_custom_database_path_is_preserved(self):
        config = self.home / ".config/rtk/config.toml"
        config.parent.mkdir(parents=True)
        config.write_text('[tracking]\nenabled = false\nhistory_days = 7\ndatabase_path = "/custom/history.db"\n')
        original = config.read_text()
        _, history = configure.configure_history(self.home)
        self.assertEqual(config.read_text(), original)
        self.assertIsNone(history)

    def test_adopts_legacy_gate_and_preserves_other_hooks(self):
        hooks = self.home / "hooks.json"
        other = {"type": "command", "command": "other hook"}
        first = {"matcher": "Bash", "hooks": [{"type": "command", "command": "legacy"}, other]}
        second = {"matcher": "Edit", "hooks": [{"type": "command", "command": "edits"}]}
        hooks.write_text(json.dumps({"hooks": {"PreToolUse": [first, second]}}))
        self.assertTrue(configure.register_gate(hooks, "/gate/rtk hook codex", "legacy"))
        groups = json.loads(hooks.read_text())["hooks"]["PreToolUse"]
        self.assertEqual(groups[0]["hooks"], [{"type": "command", "command": "/gate/rtk hook codex"}, other])
        self.assertEqual(groups[1], second)
        self.assertFalse(configure.register_gate(hooks, "/gate/rtk hook codex", "legacy"))

    def test_removes_duplicate_stock_registration_but_keeps_other_hooks(self):
        path = self.home / "hooks.json"
        gate = {"type": "command", "command": "/gate/rtk hook codex"}
        native = {"type": "command", "command": "rtk hook codex"}
        other = {"type": "command", "command": "other hook"}
        path.write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "^Bash$", "hooks": [gate]},
            {"matcher": "Bash", "hooks": [native, other]},
        ]}}))
        self.assertTrue(configure.register_gate(path, gate["command"], "legacy"))
        groups = json.loads(path.read_text())["hooks"]["PreToolUse"]
        self.assertEqual(groups, [{"matcher": "^Bash$", "hooks": [gate]},
                                  {"matcher": "Bash", "hooks": [other]}])

    def test_history_roots_are_prepared_without_the_codex_cli(self):
        config = self.home / "config.toml"
        config.write_text('[sandbox_workspace_write]\nnetwork_access = true\nwritable_roots = ["/other"]\n')
        history = self.home / "rtk/history"
        self.assertTrue(configure.configure_roots_offline(config, history))
        self.assertFalse(configure.configure_roots_offline(config, history))
        policy = tomllib.loads(config.read_text())["sandbox_workspace_write"]
        self.assertEqual(policy["writable_roots"], ["/other", str(history)])
        self.assertTrue(policy["network_access"])

    def test_codex_trust_only_targets_the_installed_hook_and_appends_history(self):
        home = self.home
        codex = home / ".codex"
        codex.mkdir(exist_ok=True)
        (codex / "config.toml").write_text('[sandbox_workspace_write]\nwritable_roots = ["/existing"]\n')
        hooks_file = codex / "hooks.json"
        audit = self.home / "requests.json"
        shim = """
import json
import sys
from pathlib import Path
hooks, audit = sys.argv[1:]
requests = []
for line in sys.stdin:
    call = json.loads(line)
    requests.append(call)
    method = call["method"]
    if "id" not in call:
        continue
    result = {}
    if method == "hooks/list":
        result = {"data": [{"hooks": [
            {"sourcePath": hooks, "command": "rtk hook codex", "eventName": "preToolUse",
             "trustStatus": "trusted" if call["id"] == 4 else "untrusted",
             "key": "fixture-key", "currentHash": "fixture-hash"},
            {"sourcePath": hooks, "command": "other hook", "eventName": "preToolUse",
             "trustStatus": "untrusted", "key": "other-key", "currentHash": "other-hash"}]}]}
    print(json.dumps({"id": call["id"], "result": result}), flush=True)
Path(audit).write_text(json.dumps(requests))
"""
        start = subprocess.Popen
        with patch.object(configure.subprocess, "Popen", side_effect=lambda _, **kw: start(
            [sys.executable, "-c", shim, str(hooks_file), str(audit)], **kw,
        )):
            self.assertTrue(configure.configure_codex(home, hooks_file, "rtk hook codex", Path("/rtk/history")))
        (write,) = [call for call in json.loads(audit.read_text()) if call["method"] == "config/batchWrite"]
        edits = {edit["keyPath"]: edit["value"] for edit in write["params"]["edits"]}
        self.assertEqual(edits["hooks.state"], {"fixture-key": {"trusted_hash": "fixture-hash"}})
        self.assertEqual(edits["sandbox_workspace_write.writable_roots"], ["/existing", "/rtk/history"])
