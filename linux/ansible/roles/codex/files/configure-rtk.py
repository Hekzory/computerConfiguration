#!/usr/bin/env python3
"""Install RTK defaults and preserve local settings while registering the Codex gate."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import queue
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import threading
import tomllib

import tomlkit

from config_edit import read_config, write_config


def configure_history(home):
    config = home / ".config/rtk/config.toml"
    original = read_config(config)
    document = tomlkit.parse(original)
    tracking = document.setdefault("tracking", {})
    tracking.setdefault("enabled", True)
    tracking.setdefault("history_days", 90)
    data = home / ".local/share/rtk"
    history = data / "history"
    database = history / "history.db"
    previous = Path(tracking.get("database_path", str(data / "history.db")))
    if previous != data / "history.db" and previous != database:
        # Keep manually configured databases outside the sandbox grant.
        return write_config(config, original, tomlkit.dumps(document)), None

    history.mkdir(mode=0o700, parents=True, exist_ok=True)
    if history.resolve() != history:
        raise ValueError("the managed RTK history directory is a symlink")
    if database.is_symlink() or (database.exists() and not database.is_file()):
        raise ValueError("the managed RTK history database is not a regular file")
    old_database = data / "history.db"
    if not database.exists() and old_database.is_file():
        with tempfile.NamedTemporaryFile(dir=history) as temporary:
            with closing(sqlite3.connect(old_database.as_uri() + "?mode=ro", uri=True)) as old:
                with closing(sqlite3.connect(temporary.name)) as copy:
                    old.backup(copy)
            try:
                os.link(temporary.name, database)
            except FileExistsError:
                # A concurrent installer already migrated the history.
                pass
    tracking["database_path"] = str(database)
    return write_config(config, original, tomlkit.dumps(document)), history


def register_gate(path, command, legacy_command):
    original = snapshot(path)
    document = json.loads(original or "{}")
    groups = document.setdefault("hooks", {}).setdefault("PreToolUse", [])
    # Adopt only the existing pilot gate and the stock Codex RTK registration.
    binary = shlex.split(legacy_command)[-1]
    recognized = {command, legacy_command, "rtk hook codex"}
    recognized.update(shlex.join([path, "hook", "codex"]) for path in (
        binary, "/usr/bin/rtk", "/usr/local/bin/rtk",
    ))
    registered = False
    for group in list(groups):
        if group.get("matcher") not in {"Bash", "^Bash$"}:
            continue
        hooks = []
        for hook in group["hooks"]:
            if hook.get("type") == "command" and hook.get("command") in recognized:
                if registered:
                    continue
                hook["command"] = command
                registered = True
            hooks.append(hook)
        if hooks:
            group["hooks"] = hooks
        elif group["hooks"]:
            groups.remove(group)
    if not registered:
        groups.append({
            "matcher": "^Bash$",
            "hooks": [{"type": "command", "command": command, "timeout": 3}],
        })
    if document == json.loads(original or "{}"):
        return False

    replace_snapshot(path, json_bytes(document), {path: original})
    return True


LEGACY_ALLOWLIST = [
    "git status",
    "git ls-tree -r --name-only HEAD",
    "gh pr checks <number>",
    "rg --files <directory>",
]
# Only known bundled policies can advance automatically. TOML trust is
# byte-for-byte, while allowlists can have different JSON formatting.
PREVIOUS_ALLOWLIST_SHA256 = {
    "bd3f9e1d23db990aba7ef69ad3edc895747f9a3af017275ab7a2f741e8cce322",
    "06d3f7024f2c69857bfc13c20d22be57dab1795c717cd2eedfd0a06d8f429d33",
    "eae6dea5a758cb8155ee85299ce7e0e440169ac69ef2a01e4451d917a62f68a3",
    "05a958c68cecb77fdfd3cd15b84ea59c09a32a38fc354bb98b28dd6eb5204c1f",
}
PREVIOUS_FILTERS_SHA256 = {
    "6cefe39a06254a6d77d721b873ee8f87b3c7f7d0a4bacc0248efc38d252d853b",
    "060a2333b6875daac4940decb5ee01dbf32cce6f41181172ad9161926d6e16e2",
    "385cca59facfd1050830220dd702a12069908279cac9a4e56751a3c5d97bf710",
    "17b03a1fbead55519757042f493b690b084bcff19d675186413863771a1ac9f8",
    "32a944209bdae6d4540c68233ff9346442f6145c114b28b8dd31a1e01c4e69c6",
    "3b153001d893d99a3f5ad3aa47689e171904a518bec1d6f417edb0bd87a67fb7",
}


def snapshot(path):
    if path.is_symlink():
        raise ValueError(f"{path.name} is a symlink")
    return path.read_bytes() if path.exists() else None


def json_bytes(document):
    return (json.dumps(document, indent=2) + "\n").encode()


def replace_snapshot(path, desired, expected):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(desired)
    try:
        # A concurrent edit or untrust must also stop the remaining writes.
        for other, original in expected.items():
            if snapshot(other) != original:
                raise ValueError(f"{other.name} changed during update; retry")
        temporary.replace(path)
        expected[path] = desired
    finally:
        temporary.unlink(missing_ok=True)


def rtk_directory(home, variable, default):
    root = Path(os.environ.get(variable, ""))
    return (root if root.is_absolute() else home / default) / "rtk"


def configure_policy(home, defaults, legacy, allowlist):
    path = rtk_directory(home, "XDG_CONFIG_HOME", ".config") / "filters.toml"
    store = rtk_directory(home, "XDG_DATA_HOME", ".local/share") / "trusted_filters.json"
    rules = home / ".codex/hooks/rtk-allowlist.json"
    paths = (path, store, rules)
    if any(p.is_symlink() or (p.exists() and not p.is_file()) for p in paths):
        return False

    expected = {p: snapshot(p) for p in paths}
    approved = json.loads(allowlist.read_bytes())
    if expected[rules] is not None:
        try:
            current = json.loads(expected[rules])
        except ValueError:
            return False
        fingerprint = sha256(json.dumps(current, separators=(",", ":")).encode()).hexdigest()
        if current not in (approved, LEGACY_ALLOWLIST) and fingerprint not in PREVIOUS_ALLOWLIST_SHA256:
            return False
    else:
        current = None

    original = expected[path]
    desired = defaults.read_bytes()
    tomllib.loads(desired.decode("utf-8"))
    digest = sha256(desired).hexdigest()
    trust = json.loads(expected[store]) if expected[store] is not None else {"version": 1, "trusted": {}}
    key = str(path.resolve())
    trusted_digest = trust["trusted"].get(key, {}).get("sha256")
    if original is not None and original != legacy.read_bytes():
        previous_digest = sha256(original).hexdigest()
        if original != desired and previous_digest not in PREVIOUS_FILTERS_SHA256:
            return False
        if trusted_digest not in (previous_digest, digest):
            return False

    # Trust precisely the packaged bytes first. A retry can finish after
    # either replacement without reviving an explicitly revoked trust entry.
    if trusted_digest != digest:
        trust["trusted"][key] = {
            "sha256": digest,
            "trusted_at": datetime.now(timezone.utc).isoformat(),
        }
        replace_snapshot(store, json_bytes(trust), expected)
    if original != desired:
        replace_snapshot(path, desired, expected)
    if current != approved:
        replace_snapshot(rules, json_bytes(approved), expected)
    return original != desired or current != approved


def configure_codex(home, hooks_file, command, history):
    # Use Codex's own hook identity and trust the one installed entry.
    with subprocess.Popen(
        ["/usr/bin/codex", "app-server", "--enable", "hooks", "--listen", "stdio://"],
        cwd=home, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True,
    ) as server:
        inbox = queue.Queue()

        def read_messages():
            try:
                for line in server.stdout:
                    inbox.put(json.loads(line))
            finally:
                inbox.put(None)

        threading.Thread(target=read_messages, daemon=True).start()

        def send(message):
            server.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            server.stdin.flush()

        def request(identifier, method, params):
            send({"id": identifier, "method": method, "params": params})
            while (reply := inbox.get(timeout=15)) is not None:
                if reply.get("id") == identifier:
                    if "result" not in reply:
                        raise ValueError(f"Codex rejected {method}")
                    return reply["result"]
            raise ValueError(f"Codex closed its connection during {method}")

        def lookup(identifier):
            result = request(identifier, "hooks/list", {"cwds": [str(home)]})
            (hook,) = (hook for group in result["data"] for hook in group["hooks"]
                       if hook["sourcePath"] == str(hooks_file) and hook["command"] == command
                       and hook["eventName"] == "preToolUse")
            return hook

        try:
            request(1, "initialize", {"clientInfo": {"name": "rtk_setup", "version": "1.0"}})
            send({"method": "initialized"})
            hook = lookup(2)
            edits = []
            if hook["trustStatus"] != "trusted":
                edits.append({
                    "keyPath": "hooks.state",
                    "value": {hook["key"]: {"trusted_hash": hook["currentHash"]}},
                    "mergeStrategy": "upsert",
                })
            codex_config = home / ".codex/config.toml"
            roots = tomllib.loads(read_config(codex_config)).get(
                "sandbox_workspace_write", {},
            ).get("writable_roots", [])
            if history is not None and str(history) not in roots:
                edits.append({
                    "keyPath": "sandbox_workspace_write.writable_roots",
                    "value": [*roots, str(history)],
                    "mergeStrategy": "replace",
                })
            if edits:
                request(3, "config/batchWrite", {"edits": edits, "reloadUserConfig": True})
                if lookup(4)["trustStatus"] != "trusted":
                    raise ValueError("Codex did not persist trust for the RTK gate")
            return bool(edits)
        finally:
            server.stdin.close()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def configure_roots_offline(path, history):
    if history is None:
        return False
    original = read_config(path)
    document = tomlkit.parse(original)
    sandbox = document.setdefault("sandbox_workspace_write", {})
    roots = sandbox.setdefault("writable_roots", [])
    if str(history) not in roots:
        roots.append(str(history))
    return write_config(path, original, tomlkit.dumps(document))


def main():
    home = Path(sys.argv[1])
    hooks_file = home / ".codex/hooks.json"
    command = shlex.join([str(home / ".codex/hooks/gate/rtk"), "hook", "codex"])
    legacy = shlex.join([
        "/usr/bin/python3", str(home / ".codex/hooks/pretool-rtk.py"), str(home / ".local/bin/rtk"),
    ])
    try:
        definitions = Path(__file__).parent
        policy_changed = configure_policy(
            home, definitions / "rtk-native-filters.toml", definitions / "rtk-legacy-filters.toml",
            definitions / "rtk-allowlist.json",
        )
        history_changed, history = configure_history(home)
        gate_changed = register_gate(hooks_file, command, legacy)
        if Path("/usr/bin/codex").is_file():
            config_changed = configure_codex(home, hooks_file, command, history)
        else:
            config_changed = configure_roots_offline(home / ".codex/config.toml", history)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, queue.Empty) as err:
        sys.exit(f"Codex RTK setup failed ({type(err).__name__}): {err}")
    changed = policy_changed or history_changed or gate_changed or config_changed
    print("updated" if changed else "unchanged")


if __name__ == "__main__":
    main()
