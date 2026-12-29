# Opt-in corporate Codex configuration

This role is separate from `codex` and is enabled explicitly through the normal
`run.sh` flow from `linux/ansible/`:

```sh
./run.sh arch-core --corporate
# The same option works with arch-desktop and arch-home.
```

The flag passes `codex_corporate_enabled=true` to the selected playbook. Its
`arch-core` portion applies the base Codex role first, then the corporate role.
Without the flag (or another explicit true value for that variable), the
corporate role is skipped. There is no activation by hostname, user name or
repository origin. Already-installed integrations stay configured when the role
is skipped; this option controls provisioning, not runtime availability.

The role installs the Jira stdio MCP and its drafting skill together. Its
locked Python environment is synchronized with uv on each corporate run.
Codex allows the listed Jira reads with `approve` and requests approval for each
write tool with `prompt`. New tools default to `prompt`. Previews use the same
policy as the write tool that provides them. The docs.vk.team policy enables
`list-repos` and `search-docs` with `approve`, so both reads run without a prompt.
The role also configures the Confluence and VK Workspace tool policies. Other
MCP servers, desktop-generated state, credentials and `hooks.state` are outside
this role's ownership.

The role deploys portable adapters, the `docs-researcher` instructions and two
hook handlers. Hook installation merges with personal handlers instead of
replacing `hooks.json`. No hook trust hash is generated or bypassed. Approve
changed user hooks through the supported client UI if requested. The SessionStart
adapter injects private context only for `gitlab.corp.mail.ru` origins. The
research role inherits its parent model, effort and permissions; its read-only
instruction does not create another sandbox.

Provide these private inputs on each target before running the role:

- `codex_corporate_skill_source` (default `~/.local/share/agent-skills`), containing
  the six externally supplied corporate skill directories. The personal `yamail` skill
  is preserved. The role creates links under `~/.agents/skills`.
- `codex_corporate_context_source` (default `~/.local/share/agent-context`), with
  `work.md` and `docs-researcher.md`. This can point at a private checkout. Context
  remains private, is copied with mode `0600`, and is never printed in diffs.
- The reviewed private MCC guard at `~/.codex/corporate/mcc-guard.sh`.
  Set `codex_corporate_mcc_guard_source` to deploy from another private file.
  With neither an installed guard nor an explicit source, the role migrates
  an existing `~/.claude/hooks/mcc-guard.sh` if present.
- The existing Confluence MCP runtime at
  `~/.local/share/mcp-servers/node_modules/.bin/confluence-mcp-server`, and a
  private `~/.config/confluence.token` (mode `0600`). This role configures that
  runtime, not npm package versions or credential issuance.

Workspace uses native Codex OAuth. Sign in to `vkworkspace-assistant` in
the MCP settings of the Codex client you use. `docs-vk-team` keeps its
existing transport. VPN/access requirements remain external prerequisites.

Private project conventions, externally supplied skills, work briefs, tokens, npm modules and OAuth state are not
committed here. A machine without these inputs fails before corporate files are
changed. Base defaults may already have been installed by the normal playbook.
Default workstation bootstrap does not apply the corporate role.

On a fresh check-mode run, private assets whose destination directories do not
exist are reported as planned, and the uninstalled hooks helper is skipped.
Prerequisite checks still run. Hook merging is covered by the synthetic tests;
repeat the check after an explicit installation to validate installed helpers.

## Adding a local Python MCP server

The base Codex role installs `uv`. Each entry in `codex_corporate_python_mcps`
gets its own project, lockfile and virtual environment under
`~/.local/share/<name>-mcp`. The role runs `uv sync --locked` as the user on
every corporate run and links the project's `skill/` to `~/.agents/skills/<name>`.
Check mode skips synchronization and migration.

1. Put `server.py`, `pyproject.toml` and `uv.lock` in `files/<name>-mcp/` and
   the skill's `SKILL.md` in `files/<name>-skill/`.
2. Add the server name to `codex_corporate_python_mcps` in `defaults/main.yml`.
   For just those four files, use `example: {}`. List extra project modules,
   skill files and private directories explicitly, as in this example.

   ```yaml
   example:
     modules: [client.py]
     skill_files: [recipes.md]
     directories: [reports]
   ```

   If a server needs a migration, `before_link` names a task file under
   `tasks/` that runs after synchronization and before the skill link changes.
   Jira uses this to preserve private instructions.
3. Add the same name under `codex_corporate_mcp_policy.mcp_servers`. Follow
   VictoriaMetrics for the interpreter path, entry point and reviewed tool
   list. Keep `default_tools_approval_mode: prompt` and extend the policy
   tests in `tests/test_codex_corporate.py`. Installation grants no tool
   approvals on its own.

## Jira first connection

Call `whoami` through the Jira MCP. On a fresh machine it returns a one-use
loopback URL. Open that page on the MCP host to enter the HTTPS base URL
(including any Jira context path), PAT and optional CA bundle and team notes.
The form tests the connection before saving settings to
`~/.config/jira/credentials` with mode 0600. Existing private settings in
that file are reused. Use `connection_setup` to rotate them. Environment
overrides are also supported (`JIRA_URL`, `JIRA_TOKEN`, `JIRA_VERIFY`,
`JIRA_CONFIG`, `JIRA_RETRY_429`).

On migration, the role extracts project-specific hints from the previous private
skill into `~/.config/jira/workflow.md` if that file is absent. Edit this
private file for team conventions, board IDs, field mappings and example
issue keys. The managed skill lives next to the installed server under
`~/.local/share/jira-mcp`. The attachments subdirectory is the staging area
for explicitly selected reports.

The Jira server supports MCP 2026-07-28 and the 2025-11-25 handshake over
stdio. Each process keeps up to eight create/edit metadata pages for 60 seconds
per credential set. A Jira write through that client clears the pages, including
on an ambiguous failure. Changes made elsewhere become visible after expiry.
Issue contents, comments and change histories are fetched live. When Jira
explicitly reports a missing changelog route and expanded history succeeds,
the client uses the expanded endpoint for five minutes before probing again.

## VictoriaMetrics profiles

The corporate role installs the VictoriaMetrics stdio MCP and its skill with a
locked Python environment. Put connection settings in the user's
`~/.config/victoriametrics/config.toml`. Use an HTTP(S) vmselect origin and a
cluster tenant. A profile named by the tool must exist in this file.

```toml
default_profile = "main"

[profiles.main]
url = "https://metrics.example.test"
tenant = "0"
```

Profiles default to HTTP/1.1. Set `http2 = true` on a profile whose endpoint
supports HTTP/2. The HTTP transport uses h2c prior knowledge. The HTTPS
transport requires HTTP/2 over TLS. The setting applies only to that profile.

Use `~/.config/victoriametrics/workflow.md` for private profile names,
label conventions and examples. Installation repoints the Codex skill link
and leaves the external skill source available for rollback until verification.
The new skill works on hosts without a previous copy.

The API calls require an exact scope and allow only the five read endpoints.
The server applies that scope to all queries and discovery selectors. Range
queries default to summaries. Choose `view="points"` for standard Prometheus
matrices. Choose `delivery="file"` to get a local JSON path for `jq`. Larger
responses also go to a file automatically. The private cache lives at
`~/.cache/victoriametrics-mcp/results`. The server deletes its files older
than three days at startup and before writing a new result. Copy a result
into the workspace to keep it longer.

Successful complete responses with explicit timestamps or bounds are cached
for 10 seconds per process, up to 32 entries and 4 MiB of response bodies.
The same upstream response can produce a range summary or a JSON file.
Instant queries at the current time and discovery with a moving window
always fetch fresh data. Set `nocache=true` on `query` or `query_range`
to bypass both the process cache and VictoriaMetrics query caching.
Set `deny_partial_response=true` to require a complete result.

The workstation role configures the MCP entry point. To enforce MCP-only
network access, run the agent shell without direct access to vmselect and
give the MCP process its own permitted route.
