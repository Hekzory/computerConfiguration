# Native Codex configuration

`arch-core` imports this role, including when used by the desktop/home playbooks
or under WSL. Apply from `linux/ansible/` with the usual `./run.sh arch-core`.
This configures Codex and installs the `tcodex` helper; it does not install the
Codex CLI or log in for you.

`tcodex` passes through Codex arguments and inherits its fish completions. On
native Linux it directly executes a private binary copy with 12×6-cell draft
previews. The patch supports the verified Arch `0.169.0+arch.1.1` x86_64 build,
checks complete source/result hashes and all 22 instruction sites, and caches
the roughly 301 MiB copy under `${XDG_CACHE_HOME:-~/.cache}/tcodex`. Unknown builds
run unmodified with a notice; the installed package stays untouched. Set
`TCODEX_PREVIEW_PATCH=0` to disable the patch. Maintenance/server commands,
pipelines and redirected streams use the installed executable.

On WSL only, detected from the kernel rather than environment variables,
interactive launches also use a PTY relay to supply terminal pixel dimensions
and track resizes for Windows Terminal's Sixel previews. Native Linux skips this
terminal setup entirely. Both paths use only Python's standard library.

The role deploys root-owned `/etc/codex/config.toml` and scripts under
`/etc/codex/hooks/`. It enables lifecycle hooks and the native footer's model with
reasoning level, used context percentage, context window size and current directory.
The main model remains a user choice. Main and planning reasoning default to
`high`; higher-precedence user settings such as `xhigh` still win.

Commands use `workspace-write` sandboxing with network access enabled. Approvals
stay `on-request` and go to the user. Downloads and API calls can run inside the
sandbox; writes outside the workspace and protected paths such as `.git/` still
need approval. Network access includes uploads and local/private destinations,
and the sandbox does not add credential read restrictions. These are defaults
for new sessions, subject to higher-precedence settings and managed requirements.
See [sandbox and approvals](https://learn.chatgpt.com/docs/agent-approvals-security).

On WSL with the NVIDIA CUDA driver, the role links `~/.local/bin/bwrap` to
`~/.config/codex/wsl-bwrap.py`. Codex 0.180.0 treats writable roots as
directories and creates a private `/dev`. The wrapper asks `/usr/bin/bwrap` to
mount just `/dev/dxg` there when Codex binds its project directory writable.
Every command in that sandbox can use the WSL GPU interface, including graphics
and compute. Read-only sessions and other Bubblewrap callers keep their original
arguments. To check after a Codex update, run
`codex sandbox -c 'sandbox_mode="workspace-write"' -- nvidia-smi -L` from a
project directory. Removing the user symlink disables this until the next role run.

The role also installs `~/.codex/rules/claude-import.rules`, selected global
command approvals: Go build/test/vet/version, `golangci-lint` (by name or
`/usr/bin/golangci-lint`, with any arguments), npm's build/check/lint/
type-check/unit scripts, `uv run pytest`, bounded journal reads, selected `ip`
show/get commands, `resolvectl status`, `getent hosts`, `systemctl --user status/cat`,
`nvim --version`, `tree-sitter --version`, `/bin/ls`, `pnpm build`,
`pnpm run build/check`, `bun run build/check` and `python3 -m unittest`.
Git approvals cover staging with `git add --`, `git add -A --` and
`git add -u --`; status, ls-files, ls-tree, rev-parse, rev-list and describe;
`git worktree list`, `git remote get-url` and `git pull --ff-only`.
GitHub CLI approvals cover PR view/list/diff/checks, run view/list/watch, repo view
and release view/list. GitLab CLI approvals cover MR view/list/diff.
Matching commands may run outside the sandbox without prompting in any project
for this user.
Rules match argument prefixes, so extra arguments are permitted too. Inline
`match` and `not_match` examples are checked by Codex when the file loads.
Build/test approvals execute repository-defined code in any repository.
Staging can execute configured Git clean filters.
The `git pull --ff-only` approval covers that prefix, including trailing
arguments that can override `--ff-only` or change the refspec.
Both agents receive instructions to use finite journal output limits; prefix
rules match the shown argument order and permit additional trailing arguments.
PowerShell, curl and headless Neovim approvals were deliberately excluded.
Restart Codex after changing rules. See [command rules](https://learn.chatgpt.com/docs/agent-configuration/rules).

### Command approvals

Start a session with `codex --approve-for-me` to send eligible sandbox
escalations to [Auto-review](https://learn.chatgpt.com/docs/sandboxing/auto-review).
`git fetch`, `git switch` and `git worktree add` use the normal sandbox
boundary. When they need to write to protected Git metadata or
create a worktree outside the writable roots, an Auto-review session sends
the escalation to the reviewer. Other eligible escalations in that session
also use Auto-review.

The role deploys root-owned `/etc/codex/requirements.toml` for direct shell
commands. Publishing Git refs, changing PRs and releases, deleting, rerunning
or canceling CI runs, running or changing workflows, and some destructive local
Git operations prompt the session reviewer. GitHub API writes use the same
policy when invoked as `gh api --method METHOD endpoint`. `gh repo delete` is blocked.

These rules use `prompt` so mobile Remote Control can handle approvals. The
default reviewer is the user. With Auto-review enabled, the reviewer can approve
these commands without a fresh human decision. With [`prompt-user`](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/app-server/README.md#managed-human-command-checkpoints),
only clients advertising `requiredHumanApproval` can receive and answer the
request, so a prompt can stay pending on the host without appearing on mobile.

Run these commands directly with the working directory supplied by the shell
tool. Prefix rules check the command and argument order. Commands embedded in
scripts, Git global options such as `-C`, and other clients such as GitHub MCP
are outside the matching scope of these rules.

### Shell and hooks

`project_doc_fallback_filenames = ["CLAUDE.md", "claude.md"]` reuses existing
project guidance. In each directory, `AGENTS.override.md` and `AGENTS.md` take
precedence; Codex reads the first non-empty matching file, not both agents' files.
The normal root-to-working-directory discovery and instruction size limit apply.
See [instruction discovery](https://learn.chatgpt.com/docs/agent-configuration/agents-md).

On Linux, Codex falls back to Bash for a fish login account; fish isn't one of
its supported execution shells. `allow_login_shell = false` keeps commands out
of login profiles (including profiles that start fish). Shell snapshots and
experimental profile loading are disabled too, and `BASH_ENV=/dev/null` prevents
non-interactive Bash from sourcing a separately configured startup script.
Child programs see `SHELL=/usr/bin/bash`; this environment variable doesn't
select Codex's own interpreter. A machine with a supported login shell such as
zsh still needs an explicit Bash selection in the shell tool. This Linux role
doesn't change native Windows execution from PowerShell to Bash.

Agent commands inherit the usual environment, with pagers disabled for ordinary
tools, Git, systemd and man. `GIT_TERMINAL_PROMPT=0` makes missing Git credentials
fail instead of waiting for terminal input. Inherited `PATH` must already expose
the tools you need; new sessions no longer recover paths from login scripts.
See [shell settings](https://learn.chatgpt.com/docs/config-file/config-reference).

The shared fish and PowerShell configs recognize `CODEX_THREAD_ID` and `CODEX_CI`
alongside `CLAUDECODE` and `CURSOR_TRACE_ID`. Even an interactive agent shell skips
banners and theme initialization, disables pagers and avoids Git credential
prompts. Fish also skips its theme download and interactive aliases, and removes
the destructive Git wrappers that wait for confirmation. Human terminals retain
their usual startup and confirmations.

Git over SSH in Codex uses `GIT_SSH_COMMAND` with `-F ~/.config/codex/ssh_config`.
In the Linux sandbox root-owned SSH includes can appear owned by nobody, so
OpenSSH rejects them before connecting. The role inlines Arch's
`/etc/ssh/ssh_config.d/*.conf` in order. Rerun the role after drop-in changes.
The user's `~/.ssh/config` stays live. This assumes Arch's stock main config
and self-contained drop-ins. The override takes precedence over Git's
`core.sshCommand` even for approved commands outside the sandbox.
Direct `ssh` commands keep their usual configuration.

For Git 2.54+, the role installs named `commit-msg` and `pre-commit` hooks through a system
Git config include. The hooks run when Codex sets `CODEX_COMMIT_CHECKS=1` in its
tool environment and coexist with repository hooks. Older Git versions and
`git commit --no-verify` skip these checks.

`commit-msg` reads Git's prepared message file, including messages from `-F`,
`--amend` and `--trailer`. It ignores Git comment lines and rejects
`Co-Authored-By:` lines, generated-with/by/using Claude/Codex/OpenAI/ChatGPT,
AI noreply addresses and the robot emoji. Subjects such as “Fix Co-Authored-By
parsing” are allowed. This replaces the per-command Bash attribution guard.

`pre-commit` checks the pending index supplied by Git, including for
`git commit -a` and commits with explicit paths.

- Gitleaks scans staged changes with full redaction. Leaks, whitespace errors
  and conflict markers reported by `git diff --cached --check` block the commit.
- Changes to `pyproject.toml`, `uv.lock`, uv config, Python version pins,
  `setup.py`, `setup.cfg` or `requirements*.{txt,in}` trigger a lock check when
  the affected project has a tracked `uv.lock`, `uv.toml`, or `[tool.uv]`
  configuration, or belongs to a uv workspace. The check honors
  `tool.uv.managed = false` and detects staged deletions of `uv.lock`.
  `uv lock --check` runs in a temporary checkout of the index with builds
  and Python downloads disabled. Check failures and a missing uv are warnings.
- ShellCheck reads staged shell scripts by extension or shebang, including
  extensionless Bash scripts. Diagnostics block the commit. A missing
  ShellCheck produces a warning and skips the check.
- Added or modified regular `.fish`, `.toml` and `.json` files must parse with
  `fish -N -n`, Python's `tomllib.loads` and `json.loads` respectively. JSON
  rejects non-finite constants. Missing fish warns once and skips only fish.
  The checks skip `templates/` directories, other suffixes such as `.j2` and
  `.jsonc`, and known JSONC paths (`.vscode/`, `tsconfig*.json`, `jsconfig*.json`,
  `zed/settings.json` and `LocalState/settings.json`). Diagnostics omit file contents.

The SSH-to-fish guard is copied unchanged from
`files/ssh-fish-guard.py`. Its deployed copy is independent of
Claude; both clients retain the same behavior and one source of truth.

Claude Code, ccodex, their configuration, plugins and credentials stay untouched.
So do auth files, user/project hooks and MCP servers.
The system config is a defaults layer, not a replacement for
user settings: a higher-precedence footer choice still wins, and explicitly
turning off `features.hooks` at a higher layer disables hooks. System hooks are
managed/trusted by Codex; no hook-trust bypass is used.

A pre-existing `/etc/codex/config.toml` or `/etc/codex/requirements.toml` must have
this role's ownership marker. Review any existing unmanaged file before
deploying. Hook scripts are installed before the configuration. Both TOML
files are validated before replacement.

Start a new Codex session after deployment and inspect `/hooks` for the handlers.
Use a recent CLI with `PreToolUse` support. A hook error/timeout is not a guaranteed
denial, so these checks must not be mistaken for a sandbox.

## RTK output filtering

On x86_64 Linux, the role installs a checksum-pinned RTK OSS
build from this repository's releases in `~/.local/bin/rtk` and registers a
user hook. The build applies the native view patch to pinned upstream RTK
OSS sources. The role trusts the hook through Codex's app server when the
Codex CLI is installed. The default allowlist enables these views of
standalone Bash commands.

| Commands | Output change |
| --- | --- |
| `rg --files` with optional roots, glob filters, or `--max-depth` | The `best-paths` operation compares the original list, a shared directory prefix and two layouts for consecutive directory groups. The compact layout indents grouped names by one space and keeps singletons in full. It picks the shortest in bytes, subject to the savings thresholds. |
| `rg -n` with a pattern, optional paths and `-g`, `--glob` or `--iglob` | Compares consecutive filename groups, file headings with full singletons and a shared directory prefix. Keeps line numbers, text and order. Single-quote regexes and paths containing spaces. A single explicit path must be a directory. |
| `nl -ba <file>` or `cat -n <file>` on one regular file | Removes only the six-column number field's left padding. Preserves its tab, original source indentation and empty lines. |
| `rg -l <pattern> <directory>`, `grep -Rn <word> <directory>`, `find <directory> -type f` with optional `-maxdepth` or `-name` | Prints the shared directory prefix once. The search forms take one existing directory. |
| `gh run view <number> --log` or `--log-failed` | Prints repeated job and step prefixes once per consecutive group. |
| `git ls-tree -r --name-only`, `git ls-files`, `git diff --name-only`, and `git show --format= --name-only HEAD` | Groups consecutive paths by directory in their original order. Selected forms accept explicit revisions, paths, or the existing staged and untracked flags. |
| `gh pr checks <number>` | Abbreviates a shared URL prefix. Every check remains in the output. |
| `git status` | Omits four exact English staging and restore hints. |
| `gh api <endpoint>`, optionally with `--paginate --slurp`, and `glab api <endpoint>` | Compacts a single validated JSON object or array while keeping its original JSON tokens. These shapes use the default GET method. |
| `go test` with package paths and selected flags including `-race`, `-count` and `-run` | Groups recognized package results by shared import path. |
| `journalctl --no-pager -n <number>` with optional boot, unit, time range, or message filters | Groups consecutive lines with the same timestamp, host and source prefix. |

The hook accepts bare arguments from its restricted alphabet and static
single-quoted arguments. See [`files/rtk-allowlist.json`](files/rtk-allowlist.json)
and [`files/pretool-rtk.py`](files/pretool-rtk.py) for the accepted forms.
Recognized views buffer up to 2 MiB of stdout. On the first diagnostic they
flush pending stdout and forward both streams directly. Merged streams
(`2>&1`) bypass filtering to preserve write order. Nonzero exits, unexpected
formats and larger streams retain their original stdout. By default a view
must save at least 64 bytes and 5% of the input. The status rule waives the
percentage threshold.
Use `RTK_DISABLED=1` for native output, including when you need full URLs or
unmodified filenames for downstream processing. Numbered searches with `rg` or `git grep`,
`rg --files`, `nl -ba` and `cat -n` support one trailing `head` with an optional positive
literal line count. Both `nl -ba` and `cat -n` also accept one static, positive, ordered
range such as `nl -ba file.py | sed -n '120,240p'`. The corresponding views
opt in with `allow_head` and `allow_sed`. Bash selects the original rows
before RTK formats them and respects `pipefail`. Other pipelines, shell
chaining and interactive commands run directly.

For a compact, read-only view of GitHub Actions logs in a non-interactive
session, request timestamp grouping explicitly.

```sh
rtk view --actions-log -- gh run view 123 -R owner/repo --log-failed
rtk view --actions-log -- gh run view --job 456 --log
```

The last argument must be `--log` or `--log-failed`. Supply a numeric run ID
or `--job` ID and optionally `-R` or `--repo` with `owner/repo`. This view
compares consecutive job and step groups with groups sharing a UTC minute.
The quoted prefix and count reconstruct each group, including identical
rows and blank continuations. A UTF-8 BOM is preserved only where GitHub
places it immediately before a timestamp. Other occurrences leave the
entire output unchanged. The hook never adds this flag. For scripts that
parse the original tab-separated rows, use `RTK_DISABLED=1 gh run view …`.

The role seeds `~/.codex/hooks/rtk-allowlist.json` and installs the native
TOML rules in `~/.config/rtk/filters.toml` for new installations and profiles
with previous shipped defaults. Upgrades require the exact trusted bytes of
the native filter file. Local edits to either policy file or revoked trust
stop both upgrades. If you already manage your filters file, you can copy views
from the [bundled TOML](files/rtk-native/filters.toml). To use a custom TOML
filter, add a rule with an exact `match_command` and review it with
`rtk trust`. Use `rtk verify --filter <name>` to run inline tests from a
trusted project-local `.rtk/filters.toml` file. An allowlist object has
priority over the shipped view for that exact command.

```json
{"command": "git status", "executable": "/usr/bin/git"}
```

The absolute tool path selects RTK's TOML filter dispatcher. Re-run
`rtk trust` after editing a filter.

`rtk gain` recognizes the hook and includes savings from native views,
manual stock filters, and trusted TOML filters. The role adds
`~/.local/share/rtk/history` to the Codex sandbox write roots, imports the
default SQLite history on the first run, and preserves a separately configured
database path. Start a new Codex session for the updated write roots.

The hook resolves approved commands to `rtk view -- <program> <args>`.
RTK selects a matching rule and loads its view from `filters.toml`. The role
uses the user configuration so these rules are available in the Codex user
namespace. Trusted project `.rtk/filters.toml` rules take priority over global
user rules. Edit either file to change a match, view, or parameter, then run
`rtk trust`.
The allowlist still gates automatic rewrites. A command without a matching
view runs directly. `RTK_NO_TOML=1` also disables the TOML views.

For example, the following trusted override for the default file list view
changes the minimum size reduction. The argument index is one-based and
counts arguments after the program name.

```toml
schema_version = 1

[filters.short-paths]
match_command = '^rg --files src$'

[filters.short-paths.view]
allowlist_key = "rg --files <directory>"
min_savings_percent = 10
min_savings_bytes = 128

[filters.short-paths.view.operation]
kind = "directory-prefix"
argument = 2
```

The [shipped filters.toml](files/rtk-native/filters.toml) shows every supported
operation and its parameters. `rtk /absolute/path/to/program ...` can also
apply a matching view through RTK's TOML dispatcher. To configure that path
in the allowlist, use the exact command and executable object shown above.

The **Codex RTK binaries** workflow builds and tests the x86_64 Linux musl
binary from the checksum-pinned source and Cargo lockfile. Publish the archive
and its SHA-256 file from a successful run under a new
`codex-rtk-v<upstream>-<revision>` release tag. Update the tag and the archive
SHA-256 in `defaults/main.yml` to deploy that release.

## Desktop browser connection

Before `mcp__cua_repl__js`, a synchronous hook checks whether the current chat has
an in-app browser connection in ChatGPT Desktop. A chat created in the CLI may
have the browser plugin available while Desktop has no window registered for
that chat. The hook opens `codex://threads/<session_id>` in Desktop when needed
and waits up to 20 seconds for a matching `getInfo` response. This may launch or
focus Desktop and switch it to the current chat; it does not start a model turn.

Desktop must already be installed and exposed as `chatgpt` or `codex-desktop` on
`PATH`; the role does not install it. Without either executable, the hook exits
immediately without probing sockets or writing cache files. Invalid input,
launch/connection errors, timeouts and unexpected helper errors also fail open:
the hook returns no approval, denial or rewritten tool input, leaving the
original browser call and normal permission checks to proceed.

The helper only probes owned sockets under `/tmp/codex-browser-use` and accepts
an `iab` backend whose metadata matches the current session. A per-session lock
prevents duplicate launches from parallel calls. Its cache under
`${XDG_CACHE_HOME:-~/.cache}/codex-browser-hook` is revalidated on every call so
Desktop restarts do not leave a stale successful marker. The socket handshake
is an internal Desktop protocol; incompatible versions fail open.

## Configuration ownership

| Owner | Files or keys |
| --- | --- |
| Base role | `/etc/codex/config.toml`, `/etc/codex/requirements.toml`, system hooks/editors, marked working agreements and `claude-import.rules` |
| Selected user policy | Leaves in `codex_user_config_updates`, paths in `codex_user_config_remove`, and names in `codex_user_disabled_skills` |
| Metrics helper | Marked `otel.environment`, exporter/trace exporter, prompt logging, HTTP metrics endpoint/protocol and its Authorization header |
| Optional corporate role | Corporate MCP policies, the Jira runtime and skill, adapters, skill links, research role and selected hook handlers |
| Desktop / account | Plugin switches, marketplaces, generated `node_repl` paths/environment, OAuth, onboarding, hook trust hashes, appearance and queue/detail preferences |
| User | All other configuration, credentials and private work context |

`codex_user_config_updates` recursively merges selected leaves; it never replaces
the whole document. Removals use lists of path components, preserving quoted or
hyphenated names. Values are parsed and checked before an atomic private write.
No credentials belong in these variables or in Git. Helpers support `--check`
without writes; Ansible calls them in check mode only if the installed editor is
available. On a fresh host the install tasks report planned changes, and user
configuration validation requires a subsequent check after installation.

Do not restore missing plugin/runtime tables from old snapshots. Their ownership
stays with the desktop; inspect effective availability in a fresh supported
session. The role preserves late search, summary, theme, memory and trust choices.

The default updates enable `features.analytics_plan_history` for the Plan tab
in `/analytics`. Telemetry and the private metrics exporter are configured
independently.
The defaults disable ambient suggestions and the Work Pets, Pages, Writing Style,
bundled LaTeX and Code Review plugins. They also disable the Hotline, Pets, Pages,
Writing Style, Safety Settings and GitHub apps.
The Codex App Tools server also excludes voice-call termination, chat
sharing and its two LaTeX tools while retaining the other app tools.
The server is disabled by default so standalone CLI sessions do not start it
without `CODEX_APP_TOOLS_PIPE_PATH`. The desktop app supplies a session override
to enable the server when its app-tools pipe is available.
`codex_user_disabled_skills` also disables the three `work-pets:*` skills, the four
`pages:*` skills and `write-like-me:write-like-me` by name, independent of cached
plugin versions. The role preserves other skill rules and places the managed
name rules after existing path overrides.
Override the policy variables to change these selections.

## Metrics

The role enables native Codex OTLP/HTTP metrics when `~/.codex/otel-token` exists,
falling back to the existing personal `~/.claude/otel-token`. Obtain the ingest
token with `make otel-token` in nginx-gateway on o-srv. Tokens stay outside Git.
With neither token available, this exporter stays off and the role removes its
metrics block on the next run. An existing Codex `[otel]` configuration or an explicit
`analytics.enabled = false` keeps this role's exporter off.

Only the metrics keys inside a marked block in `~/.codex/config.toml` are managed;
foreign tables inserted by the desktop before its END marker are preserved when
the block is migrated. Unknown telemetry fields are retained and prevent adopting
the role's exporter. The role installs `python-tomlkit` for lossless TOML edits,
validates values independently with Python's `tomllib`, and rejects a file that
changes while an update is being prepared. The file is written atomically with
mode `0600` because the native
exporter needs a static Authorization header. The token is never put into shell
environment variables or command arguments. Logs, traces and prompt export are
disabled in this block. Project-local telemetry configuration is ignored by Codex.

Metrics go to `https://otel.tsv.one/v1/metrics`, through the existing authenticated
gateway into VictoriaMetrics on o-srv. No local collector or listening port is
needed. Override `codex_otel_endpoint`, `codex_otel_machine` or
`codex_otel_token_paths` in Ansible if needed. The native `otel.environment`
resource attribute (`env` in VictoriaMetrics) identifies the machine: hostname,
with `-wsl` appended under WSL. This works from desktop and CLI launches without
a shell wrapper. Do not reuse a machine label on two different machines.

The [Codex dashboard](https://grafana.tsv.one/d/codex/codex) is provisioned by
o-srv's monitoring repo, with Machine and Model filters. Codex 0.163 exports delta
counters and histograms; totals use `sum_over_time`, including histogram `_sum`
and `_count`, rather than `rate` or `increase`. Token types overlap: input includes
cached input, and output includes reasoning output. The dashboard totals use only
`token_type="total"`. Metrics flush periodically and at process shutdown; restart
Codex after applying the role. The running session does not reload its exporter.
Apply just the Codex role with `ansible-playbook arch-core.yml --tags codex` from
`linux/ansible/` after authenticating sudo, or use the usual full playbook run.

See the [official telemetry settings](https://learn.chatgpt.com/docs/config-file/config-reference)
and [metrics catalog](https://learn.chatgpt.com/docs/config-file/config-advanced#metrics).

## Shared memory and instructions

The system defaults enable local Codex memories with `gpt-6.2-sol` for extraction
and consolidation. Built-in background memory jobs use their own reasoning
effort. The role also upgrades existing user memory overrides from GPT-6.1 Sol
and GPT-6 Astra to their GPT-6.2 equivalents. Other memory model overrides are
preserved. These background requests use Codex quota.

The role manages a marked block in `~/.codex/AGENTS.md` from
[`files/AGENTS.md`](files/AGENTS.md), preserving personal instructions outside the
block. It sets shared working agreements, not a model restriction or a minimum
reasoning effort. Start a new Codex session after deployment.

Memory contents stay on each machine under its Codex home; this repository does
not deploy memories or chat history. To bring over eligible Claude memories, use
Codex's local `/import` flow and select only memory items. In CLI 0.163.0, launch
with `codex --enable external_agent_memory_import` to expose memory imports for
that session. The importer needs reliable project scope and may skip projects
without session metadata. `/import` is unavailable during an active task or in a
remote or daemon-connected session.

Use `/memories` for chat-level controls. Turning off generation does not erase
existing memories. See the [memory documentation](https://learn.chatgpt.com/docs/customization/memories)
and [import guide](https://learn.chatgpt.com/docs/import).

## Tests

From `linux/ansible/`:

```sh
python3 -m unittest discover -s tests -p 'test_codex.py' -v
python3 -m unittest discover -s tests -p 'test_codex_commit.py' -v
python3 -m unittest discover -s tests -p 'test_agent_shells.py' -v
python3 -m unittest discover -s tests -p 'test_codex_telemetry.py' -v
```

The existing Python CI job picks these up automatically. Tests run the real scripts
over the documented JSON hook protocol, without Codex, credentials or network.
Commit checks also run directly on older Git versions. Named-hook integration
tests require Git 2.54+. The tests need Python 3.11+, tomlkit and bash. The role installs Arch's
`python-tomlkit`; CI installs `tomlkit>=0.13,<1` for the Python tests.

Shell startup tests use fish and PowerShell when installed (including `pwsh.exe`
under WSL). CI installs fish before running the full Python suite, and runs the
PowerShell case separately on Windows so neither platform's checks depend on
an optional interpreter being present on the other runner.

References: [Codex hooks](https://learn.chatgpt.com/docs/hooks),
[configuration layers](https://learn.chatgpt.com/docs/config-file/config-basic).
