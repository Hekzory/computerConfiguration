# computerConfiguration

[![ansible-lint](https://github.com/Hekzory/computerConfiguration/actions/workflows/ansible-lint.yml/badge.svg?event=push)](https://github.com/Hekzory/computerConfiguration/actions/workflows/ansible-lint.yml)

Personal infrastructure-as-code for keeping my Linux and Windows machines consistent. Single user, run locally on each machine. Two hardware profiles, laptop (battery-aware) vs not (performance-first), are selected automatically: a laptop is detected from battery presence (`is_laptop`), and the battery-hostile-for-no-reason tweaks (WiFi power saving, SATA/USB/ethernet link power) relax accordingly.

## Layout

- `linux/ansible/` — Ansible playbooks and dotfiles for Arch Linux (with CachyOS extras)
- `windows/configuration.winget` — Windows configuration (WinGet Configuration on DSC v3)
- `vpn-serv/` — VPN server config

## Linux (Arch / CachyOS)

Three layered playbooks under `linux/ansible/`, each importing the previous:

| Playbook | What it covers |
|----------|----------------|
| `arch-core.yml` | base packages, pacman/sysctl/makepkg tuning, gitconfig, fish + dotfiles, native Codex, docker (with NVIDIA detection when present), journald, systemd-resolved, udev rules, kernel module blacklist |
| `arch-desktop.yml` | desktop fonts, kitty, chrome, realtime audio group (native Linux or a VM) |
| `arch-home.yml` | personal apps (telegram, qbittorrent, vesktop), gaming group |

Run via the wrapper from `linux/ansible/`:

```bash
./run.sh arch-core      # or arch-desktop, or arch-home
./run.sh arch-core --corporate  # opt in to corporate Codex setup; works with all three
./run.sh arch-desktop --claude  # opt in to Claude Code and ccodex
./run.sh arch-home --corporate --claude  # optional roles can be combined
```

The bundled inventory targets localhost. Under WSL, use `arch-core`. The
wrapper checks the OS, the sudoers template and the Ansible collections
before asking for sudo. It maintains one user-wide ticket for the invoking
UID so workers without a terminal can use it. The first switch from a
terminal ticket to a user-wide ticket may require a second confirmation.
Subsequent runs authenticate once.

Docker cleanup keeps stopped containers and volumes, including during the
weekly timer. The playbook reads CPU vendor and total memory from the local
Linux procfs and checks pacman options with the installed `pacman-conf`.

The wrapper checks Galaxy for collection updates every seven days, or sooner
if the requirements change or a required collection is missing. Pass
`--upgrade-collections` to check for updates immediately.

On Linux and in WSL, `arch-core` creates a separate SSH signing key for each
machine. Add `~/.ssh/github_signing_ed25519.pub` to your GitHub account as a
**Signing Key** once per machine. Git then signs ordinary commits in repositories
with a GitHub HTTPS or SSH remote, and GitHub can mark them **Verified**.
For a new repository, add the GitHub remote before making the first commit.

The fish helpers `gbr` and `gswitch` carry untracked files and preserve
partially staged changes across branch switches. If a switch, rebase or push
fails, the helper keeps its stash and prints the recovery command. Check
`git status` and finish or abort any rebase before restoring the changes on
the intended branch.

`--corporate` enables the separate corporate Codex role inside the selected
playbook's `arch-core` setup. It requires the private inputs described in
[`roles/codex_corporate`](linux/ansible/roles/codex_corporate/README.md).
Without the flag, corporate provisioning is skipped; existing integrations are
preserved.

### Optional Claude Code

`./run.sh arch-core --claude` installs and configures Claude Code, ccodex,
helpers, managed policy, telemetry and mods through the separate
[`claude` role](linux/ansible/roles/claude/README.md). The flag works with all
three playbooks and combines with `--corporate` in either order. Without it,
Claude provisioning is skipped and existing installations and credentials stay
as they are. Native Codex remains part of the default setup.

### Dotfiles

User-level dotfiles live under `linux/ansible/user_home/` mirroring `$HOME` layout (e.g. `user_home/.config/fish/config.fish` → `~/.config/fish/config.fish`). The "Deploy dotfiles" task in `arch-core.yml` auto-discovers the whole tree (via `community.general.filetree`) and deploys it — adding a dotfile is just dropping the file under `user_home/`, no playbook edit needed.

### Requirements

- Arch Linux or CachyOS
- `ansible` (`pacman -S ansible`)
- User in `wheel` for sudo

## Windows

Declarative configuration via WinGet Configuration at `windows/configuration.winget`, run on DSC v3 (winget installs it from the Store on first use). Apply with `winget configure -f windows/configuration.winget` from any terminal: winget asks for elevation once, for the units marked elevated. `winget configure test -f …` shows what is out of state without changing anything. Less actively maintained than the Linux side.

Chrome and Chrome Beta use the current user's `CACertificatesWithConstraints`
policy for Russian Trusted Root CA. WinGet owns the entire policy value. The
embedded public certificate applies to the listed domains and their subdomains.
Gosuslugi is excluded. Keep both constraint lists populated when editing the
allowlist. Omitting either type permits all names of that type. The sole IP
entry is a documentation address (`192.0.2.1/32`). Avoid installing the CA
separately in Windows or Chrome.

Check `chrome://policy` for an OK status. With the current certificates,
`www.sberbank.ru` should load and `www.sberbank.com` should fail when both
chain to this CA. To roll back, remove the resource from the configuration
and delete only the `CACertificatesWithConstraints` value under
`HKCU\Software\Policies\Google\Chrome`.

Windows-side dotfiles (`.wslconfig`, the PowerShell 7 profile, Windows Terminal's settings, fastfetch's config) live under `windows/home/` and are deployed from the WSL guest: `./run.sh arch-core` there copies them into the Windows profile, together with the oh-my-posh theme it shares with Linux. Terminal's settings UI writes to the same file, so a change made there lasts until the next run; make it in the repo instead.

## CI

GitHub Actions keeps the main Ansible and shell/Fish/Python checks. The optional Claude role has a separate path-filtered workflow with static checks and offline ccodex tests; no Claude installation, latest-version matrix, or weekly runs. Changes under `vpn-serv/` trigger its offline unit tests.
