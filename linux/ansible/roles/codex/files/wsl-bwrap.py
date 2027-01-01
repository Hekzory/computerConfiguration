#!/usr/bin/python3 -IS
"""Expose the WSL GPU in Codex workspaces with a writable project root."""
import os
import stat
import sys

DXG = "/dev/dxg"


def gpu_args(args):
    # Codex passes two separators. Never interpret the user's command as flags.
    try:
        outer = args.index("--")
        inner = args.index("--", outer + 1)
        helper = args[outer + 1:inner]
        cwd = helper[helper.index("--sandbox-policy-cwd") + 1]
        dev = args.index("--dev", 0, outer)
    except (ValueError, IndexError):
        return args

    # Match both the CLI and the app server (which runs the helper by fd).
    # Read-only sessions have no writable bind for the policy directory.
    cli = args[outer - 2:outer] == ["--argv0", "codex-linux-sandbox"]
    pinned = (helper[0].startswith("/proc/self/fd/")
              and helper[1] == "--inner-exe-fd=" + os.path.basename(helper[0]))
    if not (cli or pinned):
        return args
    if ("--apply-seccomp-then-exec" not in helper or "--permission-profile" not in helper
            or args[dev - 3:dev + 2] != ["--ro-bind", "/", "/", "--dev", "/dev"]
            or DXG in args[:outer] or not os.path.isabs(cwd) or cwd == "/"):
        return args
    root = os.path.realpath(cwd)
    if not any(args[i:i + 3] == ["--bind", root, root] for i in range(dev + 2, outer - 2)):
        return args

    try:
        if not stat.S_ISCHR(os.lstat(DXG).st_mode):
            return args
    except OSError:
        return args

    # Insert before any later masks and leave every other device hidden.
    pos = dev + 2
    return args[:pos] + ["--dev-bind", DXG, DXG] + args[pos:]


if __name__ == "__main__":
    os.execv("/usr/bin/bwrap", ["bwrap", *gpu_args(sys.argv[1:])])
