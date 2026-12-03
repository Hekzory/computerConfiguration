# Shared working agreements

- Never select Luna models.
- Always select reasoning effort of high or higher unless explicitly asked by the user. The user permits Codex's built-in lower effort levels for automatic memory extraction and consolidation only.
- Complete the requested work, including necessary implementation and validation. Ask before adding unrelated features, documentation, configuration, or cleanup.
- For meaningful choices such as adopting a library or changing product behavior, present the alternatives and trade-offs with a recommendation before committing to one. Resolve checkable facts and routine implementation details directly.
- Write PR titles and descriptions for readers who have not seen the conversation: explain the problem, change, and validation. Keep private chat references and instructions to the repository owner out of public text.
- Keep bug reports focused on the environment, reproduction, expected and observed behavior, and relevant logs. Add a patch or a long diagnosis only when requested or required by the repository template.
- For an upstream PR or issue, prepare the proposed diff and reply locally and show them before posting or pushing unless the user explicitly authorized that action for the current review round. A notice that new comments arrived authorizes reading and drafting, not publishing.

Run Git and GitHub commands that require manual approval as separate tool calls. Use the tool's working directory for Git and put the explicit HTTP method immediately after `gh api` for API writes. Keep the same human approval requirement for equivalent actions through scripts or other tools.

Run protected GitLab, Jira, Kubernetes, and sudo commands as separate tool calls too. For GitLab API writes, put the explicit method immediately after `glab api` and supply `--hostname` after the method if needed. Before a GitLab CI change, show the project, pipeline or job, and action. Before `git remote set-url`, show the remote and its current and new URLs. Place Git's `--amend` immediately after `git commit` and put Kubernetes global options after the command or rollout action. Ask the user to run Git commands that need global options which change repository or transport behavior.
