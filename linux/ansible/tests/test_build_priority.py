"""Check desktop build selection and laptop makepkg defaults without a user bus."""

import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
CONF = ROOT / "etc/makepkg.conf.d/90-laptop-jobs.conf"


class DesktopBuilds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # CI runs on a headless host without PyGObject.
        with patch.dict(sys.modules, {"gi.repository": MagicMock()}):
            cls.helper = runpy.run_path(str(ROOT / "files/build-priority.py"))

    def test_compilers_and_interactive_programs(self):
        is_build = self.helper["is_build"]
        for exe in (
            "make",
            "ninja",
            "cc1",
            "cc1plus",
            "clang-23",
            "x86_64-pc-linux-gnu-g++",
            "rustc",
            "/usr/lib/go/pkg/tool/linux_amd64/compile",
        ):
            self.assertTrue(is_build(exe, 0), exe)
        for exe in (
            "clangd",
            "clang-tidy",
            "kitty",
            "codex",
            "node",
            "python",
            "link",
            "asciidoc",
        ):
            self.assertFalse(is_build(exe, 0), exe)
        for tool in ("/usr/bin/go", "/usr/bin/cargo"):
            for arg in (b"build", b"test", b"run", b"version"):
                with patch.object(
                    Path, "read_bytes", return_value=b"tool\0" + arg + b"\0"
                ):
                    self.assertEqual(is_build(tool, 0), arg in (b"build", b"test"))

    def test_desktop_scopes_and_application_services(self):
        scan = self.helper["desktop_pids"]
        with tempfile.TemporaryDirectory() as tmp:
            for i, unit in enumerate(
                (
                    "kitty-1.scope",
                    "app-editor@abc.service",
                    "daemon.service",
                    "other.slice",
                ),
                1,
            ):
                path = Path(tmp) / unit
                path.mkdir()
                (path / "cgroup.procs").write_text(f"0\n{i}\n")
            with patch.dict(scan.__globals__, APP_DIR=Path(tmp)):
                self.assertEqual(
                    sorted(scan()),
                    [(1, "kitty-1.scope"), (2, "app-editor@abc.service")],
                )

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "requires Linux pidfds")
    def test_move_only_live_builds(self):
        def pidfd(pid):
            fd = os.pidfd_open(pid)
            self.addCleanup(os.close, fd)
            return fd

        with subprocess.Popen(["true"]) as child:
            exited = pidfd(child.pid)
        live = pidfd(os.getpid())
        for batch, handles in (
            ([exited], []),
            ([exited, live], [1]),
            ([live, exited, pidfd(os.getpid())], [0, 2]),
            ([live], [0]),
        ):
            with self.subTest(handles=handles):
                bus = MagicMock()
                fds = MagicMock()
                fds.peek_fds.return_value = batch
                fds.get_length.return_value = len(batch)
                with patch.object(self.helper["GLib"], "Variant") as variant:
                    self.helper["move"](bus, fds)
                call = bus.call_with_unix_fd_list_sync
                if handles:
                    call.assert_called_once()
                    variant.assert_any_call("ah", handles)
                    self.assertIs(call.call_args.args[8], fds)
                else:
                    call.assert_not_called()


class LaptopJobs(unittest.TestCase):
    def test_parallelism_and_package_compression(self):
        with tempfile.TemporaryDirectory() as tmp:
            ninja = Path(tmp) / "ninja"
            ninja.write_text('#!/bin/sh\necho "$@"\n')
            ninja.chmod(0o700)
            for cpus, jobs in ((1, 1), (2, 1), (7, 4), (16, 8)):
                result = subprocess.check_output(
                    [
                        "bash",
                        "-ec",
                        """
                    nproc() { echo "$CPUS"; }
                    source "$1"
                    echo "$NPROC|$MAKEFLAGS|$CMAKE_BUILD_PARALLEL_LEVEL|${COMPRESSZST[*]}"
                    ninja -C build
                    ninja -j2 target
                    """,
                        "bash",
                        str(CONF),
                    ],
                    env={
                        "PATH": tmp + os.pathsep + os.environ["PATH"],
                        "CPUS": str(cpus),
                    },
                    text=True,
                )
                self.assertEqual(
                    result.splitlines(),
                    [
                        f"{jobs}|-j{jobs} -l{cpus}|{jobs}|zstd -c -z -q -9 -T{jobs} -",
                        f"-j{jobs} -C build",
                        f"-j{jobs} -j2 target",
                    ],
                )
