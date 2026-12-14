# Praxis runtime (`praxis code`)

An interactive, tool-using agent for working inside a project: terminal UI, slash commands,
file/shell/notebook/browser tools, permission modes, hooks, checkpoints with rewind, git worktrees,
context compaction, plugins, skills, background tasks, cron and `/loop`, and headless access over
the command line, HTTP and a stdio protocol for IDEs.

```bash
praxis code                                  # interactive
praxis code -p "fix the failing test" --output-format json
praxis code serve                            # HTTP + SSE        (praxis code serve --stdio for IDEs)
praxis code cmd "/plugin list"               # run any slash command, no model needed
praxis code config --reference               # every setting, its type and default
```

The interactive terminal keeps your input history across sessions (Up/Down, Ctrl+R;
`ui.history = false` turns it off), Tab-completes slash commands with their help, and prints
scheduled-job output above the prompt. Piped input (`echo "/help" | praxis code`) works too.

Choose a model with settings, never code: `--provider openai --model gpt-6-luna`,
`--set model.reasoning_effort=none`. Keys come from `OPENAI_API_KEY` / `ANTHROPIC_API_KEY`
(`model.api_key_env` overrides the variable name; a key is never sent to the wrong vendor).

## Layout: five layers, imports only point up

```
kernel/       types, errors, Registry, EventBus, shell + filesystem helpers     (depends on nothing)
config/       schema (one validated section per subsystem), layered loader, reference generator
models/ tools/ permissions/ hooks/ memory/ checkpoints/ context/ tasks/ skills/ plugins/    services
agent/        session, system prompt, the loop, slash commands, scheduled jobs
cli/ server/ sdk/                                                                 surfaces
```

`tests/unit/runtime/test_layering.py` fails the build if a module imports from a higher layer, if a
package is undeclared, or if a loose module appears at the package root.

## Built on established libraries

| Part | Library |
|---|---|
| command line, terminal output, interactive input | Typer, Rich, prompt_toolkit |
| shell commands in permission rules | bashlex (a real bash parser) |
| `glob` / `grep` | wcmatch (`**`, `{a,b}`), pathspec (`.gitignore`, `tools.respect_gitignore`) |
| notebooks | nbformat (validated writes), jupyter_client + ipykernel (a real kernel) |
| token counting for compaction | tiktoken |
| killing a command and everything it started | psutil |
| scheduled jobs | APScheduler |
| `plugin.toml`, settings | pydantic |
| `SKILL.md` headers | python-frontmatter (YAML) |
| HTTP server, browser | FastAPI, Playwright |

`notebook_run` starts ipykernel on `tools.notebook.python` (default: this interpreter), so a
project venv used there needs `ipykernel` installed. A cell that runs past
`tools.notebook.cell_timeout_seconds` is interrupted and the kernel keeps its variables.

## Every point is configurable

Settings merge, lowest priority first: defaults, `~/.praxis-code/settings.toml`,
`<project>/.praxis/settings.toml`, `<project>/.praxis/settings.local.toml`, environment
(`PRAXIS_CODE__SECTION__KEY=value`), then `--set section.key=value`. Lists (permission rules, hooks,
plugin lists) concatenate across layers; a typo'd key is an error; `/config sources` shows which layer
set each value. The full list is `praxis code config --reference`.

## Extension points (each is a registry or a folder, no core edits)

| To add | Do this |
|---|---|
| a tool | subclass `Tool`, decorate with `@register_tool` (built-ins) or ship it in a plugin's `tools.py` |
| a model provider | `PROVIDERS.register("name", factory)` in `models/factory.py` |
| a compaction strategy | `@STRATEGIES.add("name")` in `context/compaction.py`, then `context.strategy = "name"` |
| a slash command | a `.md` file in `.praxis/commands/` (`$ARGUMENTS`, `$1`..), or `@command(...)` for code |
| a skill | `.praxis/skills/<name>/SKILL.md` (scripts may live beside it and run through `bash`) |
| a hook | `[[hooks.pre_tool_use]]` etc. in settings: any command, JSON on stdin, exit 2 blocks |
| a plugin | folder with `plugin.toml`; publish via a `marketplace.toml` catalog (path or git) |

## Safety model (read this before enabling `bypass`)

* Modes: `default` asks for edits/commands, `accept_edits` allows workspace edits, `plan` is read-only
  until a plan is approved, `bypass` allows everything and refuses to start unless
  `permissions.allow_bypass = true` (or `--mode bypass` is typed explicitly).
* Rules `tool(pattern)` with precedence deny, ask, allow. Shell commands are parsed with bashlex, so
  every command that would run is checked, including ones inside `$(...)`, backticks, `<(...)`,
  loops and `if` bodies (`echo $(rm -rf x)` hits a `bash(rm *)` deny rule). Deny rules also catch
  `FOO=1 cmd`, `sudo cmd` and stacked wrappers. Allow rules never match a command with a redirect,
  a substitution or a loop, and a line that cannot be parsed is never auto-allowed.
* Rules are **guardrails, not a sandbox**: `bash` runs with your user's permissions, and
  `bash -c "..."` or a script file can do what a rule forbids. For untrusted work use a container
  or a separate OS user, and the platform's `run_in_sandbox` skill for model-written code.
* Unanswered approval prompts are denied, never left hanging. Plugin Python only loads with
  `plugins.allow_code = true`. Hooks run arbitrary commands: review them like code.
* The server binds to localhost; set `server.auth_token_env` before exposing it, and
  `server.allowed_cwd_roots` to confine sessions to chosen folders.

## Verifying it

`e2e/` holds real-run checks (no mocks of the code under test); see `e2e/README.md`.
