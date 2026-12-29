"""Run the shipped fish branch helpers against a local bare origin."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest


HELPERS = Path(__file__).resolve().parents[1] / "user_home/.config/fish/conf.d/git-helpers.fish"
FISH = shutil.which("fish")


@unittest.skipUnless(FISH, "fish is not installed")
class GitHelpers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        self.repo.mkdir()
        self.env = dict(HOME=temp.name, PATH=os.environ["PATH"], TERM="xterm-256color",
                        LC_ALL="C.UTF-8", GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
        self.git("init", "-b", "master")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.draft = self.repo / "draft"
        self.draft.write_text("base\n")
        self.file = self.repo / "file"
        self.file.write_text("initial\n")
        self.git("add", ".")
        self.git("commit", "-m", "initial")
        self.git("init", "--bare", "../origin.git")
        self.git("remote", "add", "origin", "../origin.git")
        self.git("push", "-u", "origin", "master")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, capture_output=True,
                              text=True, timeout=5, check=True).stdout.strip()

    def helper(self, *args, success=True):
        script = f"source {shlex.quote(str(HELPERS))}; {shlex.join(args)}"
        result = subprocess.run([FISH, "--no-config", "--interactive", "-c", script],
                                cwd=self.repo, env=self.env, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        if not success:
            self.assertNotIn("Successfully created", result.stdout)
            self.assertNotIn("You're on '", result.stdout)
        return result

    def test_old_stash_survives_untracked_only_and_clean_switches(self):
        self.draft.write_text("old stash\n")
        self.git("stash", "push")
        old = self.git("rev-parse", "refs/stash")
        new = self.repo / "new"
        new.write_text("new file\n")
        for command in [("gbr", "topic"), ("gswitch", "master")]:
            self.helper(*command)
            self.assertEqual(self.git("stash", "list", "--format=%H"), old)
            self.assertEqual(self.draft.read_text(), "base\n")
            self.assertEqual(new.read_text(), "new file\n")
        new.unlink()
        self.helper("gswitch", "topic")
        self.assertEqual(self.git("stash", "list", "--format=%H"), old)
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "@{upstream}"), "origin/topic")

    def test_preserves_partially_staged_changes(self):
        self.draft.write_text("staged\n")
        self.git("add", "draft")
        self.draft.write_text("unstaged\n")
        for command in [("gbr", "topic"), ("gswitch", "master")]:
            self.helper(*command)
            self.assertEqual(self.git("branch", "--show-current"), command[1])
            self.assertEqual(self.git("show", ":draft"), "staged")
            self.assertEqual(self.draft.read_text(), "unstaged\n")
            self.assertEqual(self.git("stash", "list"), "")

    def test_newer_stash_is_never_applied_or_dropped(self):
        self.git("switch", "-c", "topic")
        self.draft.write_text("work\n")
        hook = self.repo / ".git/hooks/post-checkout"
        hook.write_text("#!/bin/sh\necho other > file\ngit stash push -q -m other\n")
        hook.chmod(0o700)
        self.helper("gswitch", "master")
        self.assertEqual(self.draft.read_text(), "work\n")
        self.assertEqual(self.file.read_text(), "initial\n")
        self.assertEqual(self.git("show", "stash:file"), "other")

    def test_rejects_invalid_and_existing_branch_before_switch_or_push(self):
        self.git("branch", "existing")
        self.git("switch", "-c", "work")
        self.draft.write_text("work\n")
        for name in ["existing", "bad..name"]:
            self.helper("gbr", name, success=False)
            self.assertEqual(self.git("branch", "--show-current"), "work")
            self.assertEqual(self.draft.read_text(), "work\n")
            self.assertEqual(self.git("stash", "list"), "")
            self.assertEqual(self.git("ls-remote", "--heads", "origin", "existing"), "")

    def test_existing_remote_at_same_commit_and_unreachable_origin_stop_before_stash(self):
        self.git("push", "origin", "HEAD:refs/heads/topic")
        self.git("switch", "-c", "work")
        self.draft.write_text("work\n")
        for remote in ["../origin.git", "../missing.git"]:
            self.git("remote", "set-url", "origin", remote)
            self.helper("gbr", "topic", success=False)
            self.assertEqual(self.git("branch", "--show-current"), "work")
            self.assertEqual(self.draft.read_text(), "work\n")
            self.assertEqual(self.git("stash", "list"), "")
            self.assertEqual(self.git("branch", "--list", "topic"), "")

    def test_failed_stash_stops_before_switch(self):
        self.git("switch", "-c", "work")
        self.draft.write_text("work\n")
        (self.repo / ".git/index.lock").touch()
        self.helper("gbr", "topic", success=False)
        self.assertEqual(self.git("branch", "--show-current"), "work")
        self.assertEqual(self.draft.read_text(), "work\n")

    def test_failed_branch_creation_never_pushes(self):
        # Another checkout creates the branch after gbr's initial check.
        self.git("switch", "-c", "work")
        hook = self.repo / ".git/hooks/post-checkout"
        hook.write_text("#!/bin/sh\ngit branch topic\n")
        hook.chmod(0o700)
        self.helper("gbr", "topic", success=False)
        self.assertEqual(self.git("branch", "--show-current"), "master")
        self.assertEqual(self.git("rev-parse", "topic"), self.git("rev-parse", "master"))
        self.assertEqual(self.git("ls-remote", "--heads", "origin", "topic"), "")

    def test_never_fast_forwards_a_remote_branch_even_if_created_during_switch(self):
        old = self.git("rev-parse", "HEAD")
        self.git("--git-dir=../origin.git", "branch", "existing", old)
        self.git("commit", "--allow-empty", "-m", "ahead")
        self.git("push", "origin", "master")
        self.helper("gbr", "existing", success=False)
        self.assertEqual(self.git("--git-dir=../origin.git", "rev-parse", "existing"), old)

        # Simulate another client creating the remote branch just before push.
        self.git("switch", "master")
        hook = self.repo / ".git/hooks/post-checkout"
        hook.write_text(f"#!/bin/sh\ngit --git-dir=../origin.git branch raced {old}\n")
        hook.chmod(0o700)
        self.helper("gbr", "raced", success=False)
        self.assertEqual(self.git("--git-dir=../origin.git", "rev-parse", "raced"), old)

    def test_rejected_push_reports_local_branch_and_keeps_changes(self):
        hook = self.repo.parent / "origin.git/hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
        self.draft.write_text("draft\n")
        result = self.helper("gbr", "topic", success=False)
        self.assertEqual(self.git("branch", "--show-current"), "topic")
        self.assertIn("On branch topic", result.stderr)
        self.assertEqual(self.git("show", "stash:draft"), "draft")
        self.assertEqual(self.git("ls-remote", "--heads", "origin", "topic"), "")

    def test_conflicting_rebase_leaves_stash_untouched_and_reports_recovery(self):
        self.git("switch", "-c", "topic")
        self.file.write_text("local\n")
        self.git("commit", "-am", "local")
        self.git("switch", "master")
        self.file.write_text("remote\n")
        self.git("commit", "-am", "remote")
        self.git("push", "origin", "master:topic")
        self.draft.write_text("work\n")
        result = self.helper("gswitch", "topic", success=False)
        self.assertEqual(self.git("rev-parse", "REBASE_HEAD"), self.git("rev-parse", "topic"))
        self.assertEqual(self.draft.read_text(), "base\n")
        self.assertEqual(self.git("show", "stash:draft"), "work")
        self.assertIn("topic", result.stderr)
        self.assertIn("git stash apply --index " + self.git("rev-parse", "stash"), result.stderr)

    def test_failed_restore_keeps_its_stash(self):
        self.git("switch", "-c", "topic")
        self.draft.write_text("topic\n")
        self.git("commit", "-am", "topic")
        self.draft.write_text("work\n")
        self.helper("gswitch", "master", success=False)
        self.assertEqual(self.git("show", "stash:draft"), "work")


if __name__ == "__main__":
    unittest.main()
