# Praxis Code for VS Code

Chat with your local Praxis agent, review every edit it proposes in a diff editor, and send
problems to it with **Fix with Praxis**.

- **Chat**: the Praxis icon in the activity bar, or `Ctrl+Escape`. `Ctrl+Shift+Escape` starts a new session.
- **Review edits**: a proposed change opens as a diff. Use the editor's revert arrows on any
  hunk you do not want (or edit the right side), then **Accept change** (`Ctrl+Alt+Enter`) or
  **Reject change** (`Ctrl+Alt+Backspace`). Praxis writes exactly what you kept.
- **Context**: the open file and your selection go with each message; `Alt+K` inserts an
  `@file#L1-9` mention. The agent can also ask the editor for problems (`ide_diagnostics`),
  the selection, or to open a file.

Settings: `praxis.command` and `praxis.args` start the stdio server (default
`praxis code serve --stdio`); `praxis.initialPermissionMode`, `praxis.autoOpenDiff`,
`praxis.attachSelection`, `praxis.useCtrlEnterToSend`, `praxis.showFixActions`.

Install from a folder: `code --install-extension praxis-code-1.0.0.vsix` after
`npx @vscode/vsce package`, or run it from this folder with `code --extensionDevelopmentPath=.`.
