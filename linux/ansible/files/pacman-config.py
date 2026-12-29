"""Render pacman.conf for Ansible. Leave the actual atomic write to copy."""
from pathlib import Path
import subprocess
import sys

PAM = "usr/lib/security/pam_systemd_home.so"
GAMES = "etc/ananicy.d/00-default/Games/*"


def render(text, downloads, exclude_pam, pretty):
    if downloads < 1:
        raise ValueError("ParallelDownloads must be positive")
    options = {
        "Color": "Color",
        "ParallelDownloads": f"ParallelDownloads = {downloads}",
        "ILoveCandy": "ILoveCandy",
        "VerbosePkgLists": "VerbosePkgLists",
        "PrettyProgressBar": "PrettyProgressBar" if pretty else None,
    }
    excludes = [GAMES, PAM] if exclude_pam else [GAMES]
    result = []
    insert = None
    in_options = False
    seen = set()
    for line in text.splitlines():
        directive, separator, comment = line.partition("#")
        entry = directive.strip()
        if entry.startswith("[") and entry.endswith("]"):
            in_options = entry == "[options]"
            if in_options:
                if insert is not None:
                    raise ValueError("Duplicate [options] section")
                insert = len(result) + 1
        key, _, value = entry.partition("=")
        key = key.strip()
        # Repair options the old lineinfile tasks appended below the last
        # repository. Keep stock examples and unrelated NoExtract patterns.
        if key in options:
            replacement = options[key] if in_options and key not in seen else None
            if replacement:
                seen.add(key)
            line = replacement or ""
        elif key == "NoExtract" and {PAM, GAMES}.intersection(value.split()):
            keep = []
            for pattern in value.split():
                if pattern in (PAM, GAMES):
                    if not in_options or pattern not in excludes or pattern in seen:
                        continue
                    seen.add(pattern)
                keep.append(pattern)
            line = "NoExtract = " + " ".join(keep) if keep else ""
        else:
            result.append(line)
            continue
        if separator:
            line = (line + " " if line else "") + separator + comment
        if line:
            result.append(line)
    if insert is None:
        raise ValueError("Missing [options] section")
    missing = [v for k, v in options.items() if v and k not in seen]
    missing.extend(f"NoExtract = {pattern}" for pattern in excludes if pattern not in seen)
    result[insert:insert] = missing
    return "\n".join(result) + "\n"


def validate(text):
    # Unknown directives may only produce a warning and a zero exit code.
    return subprocess.run(["pacman-conf", "--config", "/dev/stdin"], input=text,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=15)


def main(path, downloads, pam):
    # Check the parser, not the distribution. A CachyOS kernel may be
    # installed alongside stock Arch pacman and vice versa.
    probe = validate("[options]\nPrettyProgressBar\n")
    pretty = probe.returncode == 0 and not probe.stderr.strip()
    candidate = render(path.read_text(), downloads, pam == "exclude-pam", pretty)
    check = validate(candidate)
    if check.returncode or check.stderr.strip():
        sys.exit(check.stderr.strip() or "pacman-conf rejected the configuration")
    sys.stdout.write(candidate)


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3])
