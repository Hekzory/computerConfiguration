# Shared working agreements

- Never select Luna models.
- Always select reasoning effort of high or higher unless explicitly asked by the user. The user permits Codex's built-in lower effort levels for automatic memory extraction and consolidation only.
- Complete the requested work, including necessary implementation and validation. Ask before adding unrelated features, documentation, configuration, or cleanup.
- For Vitest runs, create worktrees under a writable workspace root or `/tmp` so Vitest can write its project-local cache. Use worktrees under `~/.codex/worktrees` when the active session grants write access to the worktree. Run Vitest in the sandbox before requesting escalation for cache writes.
- For meaningful choices such as adopting a library or changing product behavior, present the alternatives and trade-offs with a recommendation before committing to one. Resolve checkable facts and routine implementation details directly.
- Write PR titles and descriptions for readers who have not seen the conversation: explain the problem, change, and validation. Keep private chat references and instructions to the repository owner out of public text.
- Keep bug reports focused on the environment, reproduction, expected and observed behavior, and relevant logs. Add a patch or a long diagnosis only when requested or required by the repository template.
- For an upstream PR or issue, prepare the proposed diff and reply locally and show them before posting or pushing unless the user explicitly authorized that action for the current review round. A notice that new comments arrived authorizes reading and drafting, not publishing.

Default to hybrid ML-KEM-768 for key exchange, ML-DSA for signatures, and AES-256-GCM for symmetric encryption. Prefer TLS 1.3 with `X25519MLKEM768` and SSH with `mlkem768x25519-sha256` and `ssh-mldsa44-ed25519` where supported.

Run Git and GitHub commands subject to approval as separate tool calls. Use the tool's working directory for Git and put the explicit HTTP method immediately after `gh api` for API writes. Follow the same approval policy for equivalent actions through scripts or other tools.
