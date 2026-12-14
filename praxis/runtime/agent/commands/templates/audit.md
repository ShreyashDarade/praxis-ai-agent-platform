---
description: audit the project for security and quality risks (override with .praxis/commands/audit.md)
---
Audit this project without changing anything. Inspect the code with glob, grep, read_file and git.
Report, ranked by severity: injection and path traversal risks, secrets in the repository,
unsafe subprocess or deserialization use, missing authentication or authorization checks,
unbounded resource use, and dependency risks. For each finding give file:line, impact and a fix.
Record the top findings in the scratchpad (section Findings). Scope: $ARGUMENTS
