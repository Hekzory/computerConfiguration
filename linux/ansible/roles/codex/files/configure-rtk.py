#!/usr/bin/env python3
"""Preserve local RTK settings and trust the installed gate through Codex."""
from contextlib import closing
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
    original = read_config(path)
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

    write_json(path, original, document)
    return True


LEGACY_ALLOWLIST = [
    "git status",
    "git ls-tree -r --name-only HEAD",
    "gh pr checks <number>",
    "rg --files <directory>",
]


def configure_allowlist(path, defaults):
    # Existing edited rules, including a deliberate empty list, belong to the user.
    if path.is_symlink():
        return False
    original = read_config(path)
    if path.exists():
        try:
            if json.loads(original) != LEGACY_ALLOWLIST:
                return False
        except ValueError:
            return False
    write_json(path, original, json.loads(defaults.read_text()))
    return True


def write_json(path, original, document):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False,
    ) as stream:
        temporary = Path(stream.name)
        json.dump(document, stream, indent=2)
        stream.write("\n")
    try:
        if read_config(path) != original:
            raise ValueError(f"{path.name} changed during update; retry")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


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
        allowlist_changed = configure_allowlist(
            home / ".codex/hooks/rtk-allowlist.json", Path(__file__).with_name("rtk-allowlist.json"),
        )
        history_changed, history = configure_history(home)
        gate_changed = register_gate(hooks_file, command, legacy)
        if Path("/usr/bin/codex").is_file():
            config_changed = configure_codex(home, hooks_file, command, history)
        else:
            config_changed = configure_roots_offline(home / ".codex/config.toml", history)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, queue.Empty) as err:
        sys.exit(f"Codex RTK setup failed ({type(err).__name__}): {err}")
    print("updated" if allowlist_changed or history_changed or gate_changed or config_changed else "unchanged")


if __name__ == "__main__":
    main()
