---
name: jira
description: Read Jira Server/Data Center tasks, JQL results, comments and linked issues through the local Jira MCP. Use for Jira work and for ticket context from a branch or issue URL. Prepare and verify explicitly requested changes.
---

Call the Jira MCP tool needed for the task directly. Use `whoami` only when checking the connection, diagnosing authentication, or identifying the current Jira account. Use `find_users` for other assignees. If a tool returns a private setup URL, give it to the user to open on the MCP host. For an expired PAT, use `connection_setup`. The user enters the HTTPS base URL and personal access token on that page. Never ask for credentials in chat.

Read an issue referenced in the task or branch, including descriptions, links and relevant comments. Use only the fields needed, follow search/comment pagination and use the comment ID from a focused-comment URL. Use get_rendered for that individual comment. For a batch, use JQL with key in (...) and explicit fields. Expand changelog for status or priority history and use list_changes for subsequent pages or a specific field. Report source_truncated if the installation only exposes a partial history.

Before drafting a task, read [templates.md](templates.md) and call project_guidance for local team conventions. Find current epic, sprint, components and typed field values from one or two recent comparable tasks. create_metadata and edit_metadata expose screen fields and allowed values. Use list_boards, board_configuration and list_sprints to resolve the board's estimation field, filter and current sprint. Submit numbers, arrays and select option objects using Jira's native types.

Write tools return a preview by default. Set preview=false to apply a requested change.

Match the user's wording in issue titles, descriptions, comments and transition notes. Keep published text direct and professional. Avoid emoji, long dashes and boilerplate.

For wiki descriptions and comments, run check_markup or inspect the preview warnings. Use Jira wiki lists and [label|URL] links. Escape literal braces in plain text; keep them outside double-brace monospace. Put multi-line JSON in a code block and YAML in {noformat}. Escape ambiguous hyphens in inline identifiers. Verify rendered descriptions after writing. Comment tools return their rendered text and stable ID. If the render check fails after posting, read that ID again.

A link is read as “issue relation target”. Use list_link_types for directional phrases and type_name for ambiguous phrases. Create an issue with its links in the same call. If Jira reports partial success, use the returned key and retry only the missing links. Resolve workflow transitions by ID or name. When a transition needs a resolution, get its choices with `list_transitions(field_id="resolution")` and use the Jira resolution ID or an unambiguous name.

For an attachment, copy the exact user-selected artifact into ~/.local/share/jira-mcp/attachments/ and pass its basename. Pass its SHA-256 as expected_sha256 on upload. You can obtain the digest while staging the file or from a preview. The tool checks size and SHA-256 against attachments with the same name and verifies the uploaded content. For an unknown write outcome, reconcile against Jira before another attempt.
