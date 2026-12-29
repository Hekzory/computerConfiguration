"""Check the pending index and commit message supplied by Git."""

from itertools import chain
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib


UV_CONFIG = {"uv.toml", ".python-version", ".python-versions"}
UV_INPUTS = sorted(UV_CONFIG | {
    "pyproject.toml", "uv.lock", "setup.py", "setup.cfg",
    "requirements*.txt", "requirements*.in",
})
SHELL_NAMES = {".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".bash_aliases"}
SHELL_SHEBANG = re.compile(
    rb"^#![ \t]*(?:\S*/)?(?:env[ \t]+(?:(?:-S|--)[ \t]+)?(?:\S*/)?)?"
    rb"(?:bash|sh|dash|ksh|busybox)(?:[ \t\r\n]|$)"
)
SHELL_DIRECTIVE = re.compile(rb"^[ \t]*#[ \t]*shellcheck[ \t]+shell=", re.MULTILINE)
ATTRIBUTION = re.compile(
    r"^[ \t]*co-authored-by[ \t]*:|generated (?:with|by|using).*(?:claude|codex|chatgpt|openai)"
    r"|(?:noreply|codex|claude|chatgpt)@(?:anthropic|openai)\.com|🤖",
    re.IGNORECASE | re.MULTILINE,
)


def check_message():
    # Git supplies the message file even for -F, --amend and --trailer.
    message = subprocess.check_output(
        ["git", "stripspace", "--strip-comments"], input=Path(sys.argv[2]).read_bytes(),
    )
    if ATTRIBUTION.search(message.decode("utf-8", errors="replace")):
        print("Codex commit-msg: remove Co-Authored-By and AI attribution from the message.", file=sys.stderr)
        return 1
    return 0


def git_paths(*args):
    output = subprocess.check_output(["git", *args])
    return [Path(os.fsdecode(path)) for path in output.split(b"\0") if path]


def check_gitleaks():
    scan = subprocess.run([
        "gitleaks", "git", "--pre-commit", "--staged", "--redact=100",
        "--no-banner", "--log-level", "warn", "--verbose",
    ])
    whitespace = subprocess.run(
        ["git", "-c", "color.ui=never", "diff", "--cached", "--check"],
        stdout=subprocess.PIPE,
    )
    # Git includes offending added lines in its diagnostic. Show only locations
    # and reasons so this check cannot print a line containing a staged secret.
    for line in whitespace.stdout.split(b"\n"):
        if line and not line.startswith(b"+"):
            print(os.fsdecode(line), file=sys.stderr)
    return scan.returncode or whitespace.returncode


def affected_uv_projects():
    changed = git_paths(
        "diff", "--cached", "--name-only", "--no-renames", "-z", "--",
        *(f":(glob)**/{name}" for name in UV_INPUTS),
    )
    if not changed:
        return set(), set(), set()
    files = git_paths(
        "ls-files", "-z", "--",
        ":(glob)**/pyproject.toml", ":(glob)**/uv.lock", ":(glob)**/uv.toml",
    )
    projects = {
        path.parent for path in files if path.name == "pyproject.toml"
    }
    affected = set()
    for path in changed:
        nearest = next((parent for parent in path.parents if parent in projects), None)
        if nearest is not None:
            affected.add(nearest)
        if path.name in UV_CONFIG:
            affected.update(project for project in projects if path.parent in project.parents)
    if not affected:
        return set(), set(), set()

    # Include a staged deletion of uv.lock so the check can report it missing.
    configured = {path.parent for path in files if path.name in {"uv.lock", "uv.toml"}}
    configured.update(path.parent for path in changed if path.name == "uv.lock")
    relevant = affected | {parent for project in affected for parent in project.parents}
    workspaces, unmanaged = set(), set()
    for project in relevant & projects:
        manifest = subprocess.check_output(["git", "cat-file", "blob", f":{project / 'pyproject.toml'}"])
        try:
            data = tomllib.loads(manifest.decode("utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError):
            continue
        tool = data.get("tool")
        settings = tool.get("uv") if isinstance(tool, dict) else None
        if not isinstance(settings, dict):
            continue
        if settings.get("managed") is False:
            unmanaged.add(project)
            continue
        configured.add(project)
        if isinstance(settings.get("workspace"), dict):
            workspaces.add(project)

    direct = affected & (configured - unmanaged)
    members = {
        project for project in affected - direct - unmanaged
        if workspaces.intersection(project.parents)
    }
    return direct, members, workspaces


def run_uv(executable, args, snapshot, project, env):
    description = "uv " + " ".join(args[:2])
    try:
        result = subprocess.run(
            [executable, *args, "--no-python-downloads"],
            cwd=snapshot / project, env=env, capture_output=True, timeout=30,
        )
    except subprocess.TimeoutExpired:
        print(f"Codex pre-commit warning: {description} timed out in {project}.", file=sys.stderr)
        return None
    if result.returncode:
        print(f"Codex pre-commit warning: {description} failed in {project}.", file=sys.stderr)
        sys.stderr.buffer.write(result.stdout + result.stderr)
        return None
    return result.stdout


def check_uv():
    projects, members, workspaces = affected_uv_projects()
    if not projects and not members:
        return 0
    executable = shutil.which("uv")
    if executable is None:
        print("Codex pre-commit warning: uv is unavailable on PATH. Skipping the lock check.", file=sys.stderr)
        return 0
    git_local_vars = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True).splitlines()
    env = {key: value for key, value in os.environ.items() if key not in git_local_vars}
    # Keep workspace members and relative path dependencies available, even
    # when the worktree has different content from the pending commit.
    with tempfile.TemporaryDirectory(prefix="codex-uv-lock-") as directory:
        snapshot = Path(directory).resolve()
        subprocess.run(
            ["git", "checkout-index", "--all", "--ignore-skip-worktree-bits", f"--prefix={snapshot}/"],
            check=True,
        )
        workspace_paths = {snapshot / workspace: workspace for workspace in workspaces}
        for member in sorted(members):
            # Ask uv to apply workspace member and exclude globs to the snapshot.
            output = run_uv(executable, ["workspace", "dir"], snapshot, member, env)
            if output is not None:
                root = workspace_paths.get(Path(os.fsdecode(output.removesuffix(b"\n"))))
                if root is not None:
                    projects.add(root)
        for project in sorted(projects):
            run_uv(executable, ["lock", "--check", "--no-build"], snapshot, project, env)
    return 0


def staged_files():
    output = subprocess.check_output([
        "git", "diff", "--cached", "--raw", "--no-renames", "--no-abbrev", "--diff-filter=AMT", "-z",
    ])
    records = iter(output.split(b"\0")[:-1])
    for header, path in zip(records, records, strict=True):
        _, mode, _, blob, _ = header.split()
        if mode not in {b"100644", b"100755"}:
            continue
        yield Path(os.fsdecode(path)), os.fsdecode(blob)


def request_blob(git, path, blob):
    # Request only object IDs from the pending index. Paths can contain newlines.
    oid = blob.encode("ascii")
    git.stdin.write(oid + b"\n")
    git.stdin.flush()
    header = re.fullmatch(rb"([0-9a-f]+) blob ([0-9]+)\n", git.stdout.readline(128))
    if not header or header[1] != oid:
        raise RuntimeError(f"could not read staged {path}")
    return int(header[2])


def staged_contents(files, *, scripts_only=False):
    files = iter(files)
    for first in files:
        with subprocess.Popen(["git", "cat-file", "--batch"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as git:
            for path, blob in chain((first,), files):
                size = request_blob(git, path, blob)
                prefix = b""
                has_shebang = False
                selected = True
                if scripts_only:
                    prefix = git.stdout.readline(min(256, size))
                    has_shebang = bool(SHELL_SHEBANG.match(prefix))
                    named = path.suffix in {".sh", ".bash"} or path.name in SHELL_NAMES
                    selected = has_shebang or (named and not prefix.startswith(b"#!"))
                    # A batch has no skip command. Drain small blobs, but
                    # reopen the batch after a large non-script instead.
                    if not selected and size > 1024 * 1024:
                        if len(prefix) < 256 and not prefix.endswith(b"\n"):
                            raise RuntimeError(f"could not read staged {path}")
                        git.terminate()
                        break
                remaining = size - len(prefix)
                body = git.stdout.read(remaining)
                if len(body) != remaining or git.stdout.read(1) != b"\n":
                    raise RuntimeError(f"could not read staged {path}")
                if selected:
                    yield path, prefix + body, has_shebang
            else:
                git.stdin.close()
                if git.wait():
                    raise RuntimeError("could not read staged objects")


def staged_scripts():
    return staged_contents(staged_files(), scripts_only=True)


def is_jsonc(path):
    # These tools accept comments even in files with a .json extension.
    return (
        ".vscode" in path.parts
        or path.match("tsconfig*.json") or path.match("jsconfig*.json")
        or path.name == "settings.json" and path.parent.name in {"zed", "LocalState"}
    )


def reject_constant(_):
    # json.loads otherwise accepts NaN and Infinity.
    raise ValueError


def staged_configs():
    for path, blob in staged_files():
        if path.suffix not in {".fish", ".toml", ".json"} or "templates" in path.parts:
            continue
        if path.suffix == ".json" and is_jsonc(path):
            continue
        yield path, blob


def check_syntax():
    failed = False
    fish = shutil.which("fish")
    warned = False
    for path, content, _ in staged_contents(staged_configs()):
        try:
            if path.suffix == ".toml":
                tomllib.loads(content.decode("utf-8"))
            elif path.suffix == ".json":
                json.loads(content, parse_constant=reject_constant)
            elif fish:
                result = subprocess.run([fish, "-N", "-n"], input=content, capture_output=True)
                if result.returncode:
                    # Fish diagnostics include source lines, which can contain secrets.
                    print(f"{path}: invalid fish syntax (fish -N -n)", file=sys.stderr)
                    failed = True
            elif not warned:
                print("Codex pre-commit warning: fish is unavailable on PATH. Skipping fish files.", file=sys.stderr)
                warned = True
        except (ValueError, RecursionError) as error:
            # Do not echo parser messages containing fragments of a config file.
            line = getattr(error, "lineno", None)
            location = f":{line}:{error.colno}" if line else ""
            print(f"{path}{location}: invalid {path.suffix[1:].upper()} syntax", file=sys.stderr)
            failed = True
    return int(failed)


def check_shellcheck():
    failed = False
    for path, content, has_shebang in staged_scripts():
        command = ["shellcheck", "--format=gcc"]
        if not has_shebang and not SHELL_DIRECTIVE.search(content):
            command.append("--shell=bash")
        # Use the nearest existing directory so ShellCheck finds project config.
        directory = next(parent for parent in path.parents if parent.is_dir())
        try:
            result = subprocess.run(
                [*command, "-"], input=content, cwd=directory, stdout=subprocess.PIPE,
            )
        except FileNotFoundError:
            print("Codex pre-commit warning: ShellCheck is unavailable on PATH. Skipping.", file=sys.stderr)
            return int(failed)
        for line in result.stdout.splitlines():
            if line.startswith(b"-:"):
                line = os.fsencode(path) + line[1:]
            sys.stderr.buffer.write(line + b"\n")
        failed |= result.returncode != 0
    return int(failed)


if __name__ == "__main__":
    name = sys.argv[1]
    check = {
        "gitleaks": check_gitleaks, "uv": check_uv, "shellcheck": check_shellcheck,
        "syntax": check_syntax, "message": check_message,
    }[name]
    try:
        sys.exit(check())
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        warning = " warning" if name == "uv" else ""
        event = "commit-msg" if name == "message" else "pre-commit"
        print(f"Codex {event}{warning}: {name} check could not run ({error}).", file=sys.stderr)
        sys.exit(0 if name == "uv" else 1)
