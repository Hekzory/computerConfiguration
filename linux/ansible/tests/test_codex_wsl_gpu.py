"""Check Bubblewrap argument handling without a GPU or a Codex install."""
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("wsl_bwrap", ROOT / "roles/codex/files/wsl-bwrap.py")
WRAPPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WRAPPER)


BASE = ["--as-pid-1", "--new-session", "--die-with-parent",
        "--ro-bind", "/", "/", "--dev", "/dev"]
PROJECT = ["--bind", "/work", "/work"]
FLAGS = ["--bind", "/tmp", "/tmp", "--ro-bind", "/work/.git", "/work/.git",
         "--unshare-user", "--unshare-pid", "--cap-drop", "ALL"]
CLI = ["--argv0", "codex-linux-sandbox", "--", "/usr/bin/codex"]
SERVER = ["--", "/proc/self/fd/8", "--inner-exe-fd=8"]
HELPER = ["--launcher-statm-fd=4", "--sandbox-policy-cwd", "/work",
          "--command-cwd", "/work/subdir", "--permission-profile", "{}",
          "--apply-seccomp-then-exec", "--"]
COMMAND = ["python3", "test file.py", "--", "--dev", "/dev"]


class WslGpu(unittest.TestCase):
    @patch.object(WRAPPER, "DXG", "/dev/null")
    def test_only_one_device_added_after_private_dev(self):
        for launch in (CLI, SERVER):
            tail = PROJECT + FLAGS + launch + HELPER + COMMAND
            self.assertEqual(WRAPPER.gpu_args(BASE + tail), BASE +
                             ["--dev-bind", "/dev/null", "/dev/null"] + tail)

    @patch.object(WRAPPER, "DXG", "/dev/null")
    def test_other_invocations_and_masks_are_preserved(self):
        launch = CLI + HELPER + COMMAND
        for args in (
            ["--help"],
            BASE + ["--", "/bin/true"],
            BASE + FLAGS + launch,
            BASE + PROJECT + ["--", "bash"] + HELPER + COMMAND,
            BASE + PROJECT + CLI + ["--"] + HELPER,
            BASE + PROJECT + ["--ro-bind", "/dev/null", "/dev/null"] + launch,
            BASE + CLI + HELPER + PROJECT,
        ):
            with self.subTest(args=args):
                self.assertEqual(WRAPPER.gpu_args(args.copy()), args)

    def test_missing_or_non_device_path(self):
        args = BASE + PROJECT + FLAGS + SERVER + HELPER + COMMAND
        for path in (__file__, __file__ + ".missing"):
            with patch.object(WRAPPER, "DXG", path):
                self.assertEqual(WRAPPER.gpu_args(args.copy()), args)
