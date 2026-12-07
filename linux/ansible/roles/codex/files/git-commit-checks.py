"""Check the index supplied by Git's pre-commit hook."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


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
        return []
    projects = {
        path.parent
        for path in git_paths("ls-files", "-z", "--", ":(glob)**/pyproject.toml")
    }
    affected = set()
    for path in changed:
        nearest = next((parent for parent in path.parents if parent in projects), None)
        if nearest is not None:
            affected.add(nearest)
        if path.name in UV_CONFIG:
            affected.update(project for project in projects if path.parent in project.parents)
    return sorted(affected)


def check_uv():
    projects = affected_uv_projects()
    if not projects:
        return 0
    git_local_vars = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True).splitlines()
    env = {key: value for key, value in os.environ.items() if key not in git_local_vars}
    # Keep workspace members and relative path dependencies available, even
    # when the worktree has different content from the pending commit.
    with tempfile.TemporaryDirectory(prefix="codex-uv-lock-") as snapshot:
        subprocess.run(
            ["git", "checkout-index", "--all", "--ignore-skip-worktree-bits", f"--prefix={snapshot}/"],
            check=True,
        )
        for project in projects:
            try:
                result = subprocess.run(
                    ["uv", "lock", "--check", "--no-build", "--no-python-downloads"],
                    cwd=Path(snapshot) / project, env=env, capture_output=True, timeout=30,
                )
            except subprocess.TimeoutExpired:
                print(f"Codex pre-commit warning: uv lock --check timed out in {project}.", file=sys.stderr)
                continue
            if result.returncode:
                print(f"Codex pre-commit warning: uv lock --check failed in {project}.", file=sys.stderr)
                sys.stderr.buffer.write(result.stdout + result.stderr)
    return 0


def staged_scripts():
    output = subprocess.check_output([
        "git", "diff", "--cached", "--raw", "--no-renames", "--no-abbrev", "--diff-filter=AMT", "-z",
    ])
    records = iter(output.split(b"\0")[:-1])
    for header, path in zip(records, records, strict=True):
        _, mode, _, blob, _ = header.split()
        if mode not in {b"100644", b"100755"}:
            continue
        filename = Path(os.fsdecode(path))
        with subprocess.Popen(["git", "cat-file", "blob", blob], stdout=subprocess.PIPE) as git:
            first_line = git.stdout.readline(256)
            has_shebang = bool(SHELL_SHEBANG.match(first_line))
            named_script = filename.suffix in {".sh", ".bash"} or filename.name in SHELL_NAMES
            is_script = has_shebang or (named_script and not first_line.startswith(b"#!"))
            if is_script:
                content = first_line + git.stdout.read()
            elif first_line:
                git.terminate()
                continue
            if git.wait():
                raise RuntimeError(f"could not read staged {filename}")
        if is_script:
            yield filename, content, has_shebang


def check_shellcheck():
    failed = False
    for path, content, has_shebang in staged_scripts():
        command = ["shellcheck", "--format=gcc"]
        if not has_shebang and not SHELL_DIRECTIVE.search(content):
            command.append("--shell=bash")
        # Use the nearest existing directory so ShellCheck finds project config.
        directory = next(parent for parent in path.parents if parent.is_dir())
        result = subprocess.run(
            [*command, "-"], input=content, cwd=directory, stdout=subprocess.PIPE,
        )
        for line in result.stdout.splitlines():
            if line.startswith(b"-:"):
                line = os.fsencode(path) + line[1:]
            sys.stderr.buffer.write(line + b"\n")
        failed |= result.returncode != 0
    return int(failed)


if __name__ == "__main__":
    name = sys.argv[1]
    check = {"gitleaks": check_gitleaks, "uv": check_uv, "shellcheck": check_shellcheck}[name]
    try:
        sys.exit(check())
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        warning = " warning" if name == "uv" else ""
        print(f"Codex pre-commit{warning}: {name} check could not run ({error}).", file=sys.stderr)
        sys.exit(0 if name == "uv" else 1)
