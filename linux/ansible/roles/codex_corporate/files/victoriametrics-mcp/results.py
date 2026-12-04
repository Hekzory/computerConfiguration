"""Private VictoriaMetrics JSON cache for local processing."""

import os
from pathlib import Path
import re
import stat
import tempfile
import time
from uuid import uuid4

from client import MetricsError

RETENTION_SECONDS = 3 * 24 * 60 * 60
CACHE_FILE = re.compile(r"(?:metrics-[0-9a-f]{32}|\.pending-[a-z0-9_]{8})\.json")


def result_directory():
    return Path(os.environ.get(
        "VICTORIAMETRICS_RESULT_DIR", Path.home() / ".cache/victoriametrics-mcp/results",
    )).absolute()


def expire_results(root=None):
    if root is None:
        root = result_directory()
    try:
        current = root.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(current.st_mode) or current.st_uid != os.getuid() or current.st_mode & 0o077:
        raise MetricsError("The local results directory must be private (mode 0700).")
    cutoff = time.time() - RETENTION_SECONDS
    for path in root.iterdir():
        if not CACHE_FILE.fullmatch(path.name):
            continue
        try:
            item = path.lstat()
            if stat.S_ISREG(item.st_mode) and item.st_uid == os.getuid() and item.st_mtime < cutoff:
                path.unlink()
        except FileNotFoundError:
            continue


def write_result(payload):
    root = result_directory()
    pending = None
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        expire_results(root)
        with tempfile.NamedTemporaryFile(dir=root, prefix=".pending-", suffix=".json", delete=False) as output:
            pending = Path(output.name)
            output.write(payload)
        path = root / f"metrics-{uuid4().hex}.json"
        pending.replace(path)
    except OSError as exc:
        if pending is not None:
            pending.unlink(missing_ok=True)
        raise MetricsError("Could not save the result to the local VictoriaMetrics results directory.") from exc
    return path
