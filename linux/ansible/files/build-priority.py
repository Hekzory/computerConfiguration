"""Give desktop builds a lower CPU weight without limiting parallelism."""

import os
import re
import select
import time
from functools import lru_cache
from pathlib import Path

from gi.repository import Gio, GLib

APP = f"/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/app.slice/"
APP_DIR = Path("/sys/fs/cgroup" + APP)
COMPILER = re.compile(
    r"(?:[\w.]+-)*(?:gcc|g\+\+|clang|clang\+\+|ld|ld\.bfd|ld\.lld|as)(?:-\d+)?"
)
TOOLS = {
    "make",
    "gmake",
    "ninja",
    "cc1",
    "cc1plus",
    "lto1",
    "lto-wrapper",
    "collect2",
    "lld",
    "rustc",
    "ccache",
}


@lru_cache(maxsize=512)
def is_tool(exe):
    name = os.path.basename(exe)
    if name in TOOLS or COMPILER.fullmatch(name):
        return True
    if name in {"compile", "link", "asm", "cgo"}:
        return "/pkg/tool/" in exe
    return False


def is_build(exe, pid):
    if exe.endswith(("/go", "/cargo")):
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        return len(args) > 1 and args[1] in {
            b"build",
            b"check",
            b"test",
            b"bench",
            b"install",
        }
    return is_tool(exe)


def desktop_pids():
    # KDE can launch the same application as a scope or an app-*.service.
    for unit in APP_DIR.glob("*"):
        if not (
            unit.name.endswith(".scope")
            or (unit.name.startswith("app-") and unit.name.endswith(".service"))
        ):
            continue
        try:
            pids = (unit / "cgroup.procs").read_text().split()
        except (FileNotFoundError, PermissionError):
            continue
        for pid in pids:
            if pid != "0":
                yield int(pid), unit.name


def candidates():
    fds = Gio.UnixFDList.new()
    for pid, unit in desktop_pids():
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
            if not is_build(exe, pid):
                continue
            proc = Path(f"/proc/{pid}")
            fd = os.pidfd_open(pid)
            try:
                group = (proc / "cgroup").read_text().strip()
                if (
                    group != f"0::{APP}{unit}"
                    or proc.stat().st_uid != os.getuid()
                    or os.readlink(proc / "exe") != exe
                ):
                    continue
                for task in (proc / "task").iterdir():
                    try:
                        tid = int(task.name)
                        if os.getpriority(os.PRIO_PROCESS, tid) < 10:
                            os.setpriority(os.PRIO_PROCESS, tid, 10)
                    except ProcessLookupError:
                        pass
                fds.append(fd)
                if fds.get_length() == 64:
                    break
            finally:
                os.close(fd)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            # A compiler may exit or exec between any two reads.
            continue
    return fds


def move(bus, fds):
    # Short builds can exit while we scan the remaining desktop processes.
    # D-Bus handles are indices into the original FD list, even across gaps.
    pidfds = fds.peek_fds()
    poller = select.poll()
    for fd in pidfds:
        poller.register(fd, select.POLLIN)
    exited = {fd for fd, _ in poller.poll(0)}
    handles = [i for i, fd in enumerate(pidfds) if fd not in exited]
    if not handles:
        return

    # A transient scope lives until its last child exits, independently of
    # this helper. PID file descriptors prevent targeting a recycled PID.
    props = [
        ("Slice", GLib.Variant("s", "background.slice")),
        ("CollectMode", GLib.Variant("s", "inactive-or-failed")),
        ("PIDFDs", GLib.Variant("ah", handles)),
    ]
    name = f"desktop-build-{time.monotonic_ns()}.scope"
    bus.call_with_unix_fd_list_sync(
        "org.freedesktop.systemd1",
        "/org/freedesktop/systemd1",
        "org.freedesktop.systemd1.Manager",
        "StartTransientUnit",
        GLib.Variant("(ssa(sv)a(sa(sv)))", (name, "fail", props, [])),
        None,
        Gio.DBusCallFlags.NONE,
        3000,
        fds,
        None,
    )


def main():
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    while True:
        fds = candidates()
        if fds.get_length():
            try:
                move(bus, fds)
            except GLib.Error as error:
                if Gio.DBusError.get_remote_error(error) not in {
                    "org.freedesktop.DBus.Error.UnixProcessIdUnknown",
                    "org.freedesktop.systemd1.NoSuchProcess",
                }:
                    print(error, flush=True)
        del fds
        time.sleep(1)


if __name__ == "__main__":
    main()
