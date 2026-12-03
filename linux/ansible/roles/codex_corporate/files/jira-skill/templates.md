# Drafting Jira tasks

Use recent tasks by the same author in the same project as examples. Read optional private conventions with project_guidance. Write naturally in the user's language. Typical sections are context, requested change and verifiable acceptance criteria. Use plain text for a small task.

## Project fields

Select the current board, component and epic by comparing recent issues. For similar field names, use the estimation field reported by the relevant board and check the create/edit screen. Verify sprint IDs against active and future sprints. Cascading selects take an option object, Story Points and sprint IDs usually take numbers. Resolve Jira usernames from Jira itself.

Where the team uses this estimation scale, 0.5 covers a few familiar steps, 1 covers longer familiar work, 2 covers research, development, substantial testing or coordinated updates, and 3 covers unfamiliar work that requires other teams' expertise. Suggest the estimate with the draft. Check comparable work in the board filter and ask when a task falls between levels. Apply the scale only in projects where the team uses it.

## Frontend change

Give the backend context, old and new request or response shapes, HTTP status changes and concrete acceptance criteria. Highlight incompatible changes. Link the API specification for implementation details.

## Backend feature or migration

Describe what moves and where, current behaviour, compatibility requirements and deliberate behaviour changes with their rationale. Identify known follow-up work.

## Infrastructure or CI

Explain the reason, reference the existing implementation if applicable, and list the affected jobs, settings and outputs. Include concrete verification and the intended scope.
