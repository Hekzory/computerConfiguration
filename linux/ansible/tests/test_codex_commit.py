"""Exercise the named hooks through Git's real pre-commit entry point."""

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

FILES = Path(__file__).resolve().parents[1] / "roles/codex/files"


class CommitChecks(unittest.TestCase):
    def setUp(self):
        version = subprocess.check_output(["git", "--version"], text=True).split()[2]
        if tuple(map(int, version.split(".")[:2])) < (2, 54):
            self.skipTest("Named Git hooks require Git 2.54+")
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = temp / "repo"
        self.repo.mkdir()
        config = temp / "gitconfig"
        config.write_text((FILES / "git-commit-checks.gitconfig").read_text().replace(
            "/usr/bin/python3 /etc/codex/hooks/git-commit-checks.py",
            shlex.join([sys.executable, str(FILES / "git-commit-checks.py")]),
        ))
        scanner = temp / "gitleaks"
        scanner.write_text("#!/bin/sh\nexit 0\n")
        scanner.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{temp}:{os.environ['PATH']}",
            "GIT_CONFIG_SYSTEM": str(config),
            "GIT_CONFIG_NOSYSTEM": "0",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "CODEX_COMMIT_CHECKS": "1",
            "UV_CACHE_DIR": str(temp / "uv-cache"),
            "UV_OFFLINE": "1",
        }
        self.git("init", "--initial-branch=main")

    def git(self, *args, check=True):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env,
            capture_output=True, text=True, timeout=15, check=check,
        )

    def stage(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        self.git("add", "--", name)
        return path

    def test_codex_scope_and_repository_hook(self):
        self.git("config", "core.hooksPath", ".custom-hooks")
        hook = self.repo / ".custom-hooks/pre-commit"
        hook.parent.mkdir()
        hook.write_text("#!/bin/sh\necho project-hook >&2\n")
        hook.chmod(0o755)
        self.stage("file.txt", "sensitive-looking value  \n")

        rejected = self.git("commit", "-m", "Whitespace", check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("trailing whitespace", rejected.stderr)
        self.assertNotIn("sensitive-looking value", rejected.stderr)

        self.env.pop("CODEX_COMMIT_CHECKS")
        self.assertIn("project-hook", self.git("commit", "-m", "Outside Codex").stderr)

    @unittest.skipUnless(shutil.which("shellcheck"), "ShellCheck is unavailable")
    def test_staged_shell_content_and_commit_with_paths(self):
        good = '#!/usr/bin/env bash\nprintf "%s\\n" "$1"\n'
        bad = '#!/usr/bin/env -S bash -eu\nprintf "%s\\n" $1\n'
        path = self.stage("bin/with spaces", bad)
        path.write_text(good)
        rejected = self.git("commit", "-m", "Staged script", check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("bin/with spaces:2:", rejected.stderr)
        self.assertIn("SC2086", rejected.stderr)
        self.git("commit", "-m", "Use selected path", "--", "bin/with spaces")

        path.write_text(bad)
        rejected = self.git("commit", "-am", "Stage automatically", check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("SC2086", rejected.stderr)

    @unittest.skipUnless(shutil.which("uv"), "uv is unavailable")
    def test_uv_checks_staged_metadata_and_warns(self):
        original = '[project]\nname = "test-project"\nversion = "1"\nrequires-python = ">=3.12"\n'
        path = self.stage("python service/pyproject.toml", original)
        subprocess.run(["uv", "lock"], cwd=path.parent, env=self.env,
                       capture_output=True, timeout=10, check=True)
        self.git("add", "--", "python service/uv.lock")
        path.write_text(original.replace('"1"', '"2"'))
        clean = self.git("commit", "-m", "Pinned project")
        self.assertNotIn("uv lock --check", clean.stderr)

        self.git("add", "--", "python service/pyproject.toml")
        path.write_text(original)
        stale = self.git("commit", "-m", "Change staged metadata")
        self.assertIn("uv lock --check failed in python service", stale.stderr)
        self.assertIn("lockfile", stale.stderr)
