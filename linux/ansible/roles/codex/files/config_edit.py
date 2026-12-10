"""Lossless, validated and atomic updates to private Codex configuration."""
import copy
import os
from pathlib import Path
import tempfile
import tomllib

import tomlkit

MEMORY_MODEL_UPGRADES = {"gpt-6.1-sol": "gpt-6.2-sol", "gpt-6-astra": "gpt-6.2-astra"}


def delete_path(document, path):
    """Delete one owned key and empty parent tables, preserving other values."""
    current = document
    parents = []
    for key in path[:-1]:
        if key not in current:
            return
        parents.append((current, key))
        current = current[key]
        if not isinstance(current, dict):
            raise ValueError("owned path crosses a non-table value")
    current.pop(path[-1], None)
    for parent, key in reversed(parents):
        if parent[key]:
            break
        del parent[key]


def merge(document, updates):
    for key, value in updates.items():
        if isinstance(value, dict):
            if key not in document:
                document[key] = tomlkit.table()
            if not isinstance(document[key], dict):
                raise ValueError("owned path crosses a non-table value")
            merge(document[key], value)
        else:
            document[key] = value


def read_config(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Codex config is a symlink; review it before editing")
    return path.read_text() if path.exists() else ""


def write_config(path, original, desired, check=False, private=True):
    """Refuse stale snapshots and validate before atomic, private replacement."""
    path = Path(path)
    tomllib.loads(desired)
    changed = desired != original or (private and path.exists() and (path.stat().st_mode & 0o777) != 0o600)
    if changed and not check:
        if read_config(path) != original:
            raise ValueError("Codex configuration changed during update; retry")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".config.toml-", dir=path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(desired)
            if read_config(path) != original:
                raise ValueError("Codex configuration changed during update; retry")
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    return changed


def disable_skills(document, names):
    """Keep other skill rules and append owned name rules after path overrides."""
    if not names:
        return
    merge(document, {'skills': {}})
    skills = document['skills']
    if 'config' not in skills:
        skills['config'] = tomlkit.aot() if isinstance(skills, tomlkit.items.Table) else []
    entries = skills['config']
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ValueError('invalid skills.config rules')
    names = list(dict.fromkeys(names))
    desired = [entry for entry in entries if entry.get('name') not in names]
    desired.extend({'name': name, 'enabled': False} for name in names)
    if entries == desired:
        return
    for index in reversed(range(len(entries))):
        if entries[index].get('name') in names:
            del entries[index]
    for name in names:
        entries.append({'name': name, 'enabled': False})


def configure(path, updates, removals=(), check=False, disabled_skills=(), writable_roots=()):
    original = read_config(path)
    expected = copy.deepcopy(tomllib.loads(original))
    document = tomlkit.parse(original)
    for owned_path in removals:
        if not owned_path or not all(isinstance(key, str) for key in owned_path):
            raise ValueError("invalid owned path")
        delete_path(document, owned_path)
        delete_path(expected, owned_path)
    merge(document, updates)
    # Independent plain-value merge verifies that no unrelated values changed.
    def plain_merge(target, values):
        for key, value in values.items():
            if isinstance(value, dict):
                plain_merge(target.setdefault(key, {}), value)
            else:
                target[key] = value
    plain_merge(expected, updates)
    if writable_roots:
        merge(document, {'sandbox_workspace_write': {}})
        sandbox = document['sandbox_workspace_write']
        roots = expected.setdefault('sandbox_workspace_write', {}).setdefault('writable_roots', [])
        if not isinstance(roots, list) or not all(isinstance(root, str) for root in roots):
            raise ValueError('invalid sandbox_workspace_write.writable_roots')
        if 'writable_roots' not in sandbox:
            sandbox['writable_roots'] = []
        for root in writable_roots:
            if not Path(root).is_absolute():
                raise ValueError('writable root must be absolute')
            if root not in roots:
                roots.append(root)
                sandbox['writable_roots'].append(root)
    memories = expected.get("memories")
    if isinstance(memories, dict):
        for key in ("extract_model", "consolidation_model"):
            model = memories.get(key)
            if isinstance(model, str) and model in MEMORY_MODEL_UPGRADES:
                memories[key] = MEMORY_MODEL_UPGRADES[model]
                document["memories"][key] = memories[key]
    disable_skills(document, disabled_skills)
    disable_skills(expected, disabled_skills)
    desired = tomlkit.dumps(document)
    if tomllib.loads(desired) != expected:
        raise ValueError("unexpected configuration change")
    return write_config(path, original, desired, check)
