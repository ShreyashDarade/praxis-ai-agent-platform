"""One validated section per subsystem.

Adding a knob means adding a field here (with a default and a comment); the
loader, `/config`, environment overrides and the docs pick it up from the
schema, so there is one place that says what is configurable.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo'd key is an error, not silence


class ModelSection(_Section):
    provider: str = "anthropic"
    name: str = "claude-sonnet-5-5"
    max_tokens: int = Field(default=8192, ge=1)
    temperature: float | None = None
    # Which environment variable holds the key. None picks the provider's own
    # default (ANTHROPIC_API_KEY / OPENAI_API_KEY), so switching `provider`
    # can never send one vendor's key to another.
    api_key_env: str | None = None
    base_url: str | None = None  # point at a gateway or a local test server
    request_timeout_seconds: float = 120.0
    # Models that reason by default may refuse tool calls unless this is set
    # (e.g. "none" for some OpenAI models). None sends nothing.
    reasoning_effort: str | None = None
    # Cost guard: refuse to call the model once this many tokens (input +
    # output) have been spent. With `budget_ledger` set the running total is
    # kept in that file, so it holds across processes and restarts.
    budget_tokens: int | None = Field(default=None, ge=1)
    budget_ledger: str | None = None
    # Transient failures (rate limits, 5xx, timeouts, dropped connections) are retried
    # with exponential backoff, only if nothing had been streamed yet. Auth errors,
    # bad requests and an exhausted budget are never retried.
    max_retries: int = Field(default=2, ge=0, le=10)
    retry_base_seconds: float = Field(default=1.0, ge=0)


class AgentSection(_Section):
    max_iterations: int = Field(default=50, ge=1)
    system_prompt_file: str | None = None  # replaces the built-in base prompt
    system_prompt_append: str = ""  # added after it
    include_environment: bool = True


class PermissionsSection(_Section):
    # read_only    nothing may change (scratch folder and scratchpad notes excepted)
    # default      ask before any edit, command or network access
    # accept_edits workspace edits run automatically; commands still ask (controlled automatic)
    # plan         read-only until a plan is approved, then `after_plan_mode`
    # bypass       everything runs, but only inside the workspace + additional_dirs, and deny
    #              rules still apply (full automatic within explicit boundaries)
    # auto         workspace edits and read-only/test commands run; other commands ask
    # dont_ask     nothing asks: anything not allowed by rule or mode is denied
    mode: Literal["read_only", "default", "accept_edits", "plan", "auto", "dont_ask", "bypass"] = (
        "default"
    )
    # Rules look like `bash(git status*)`, `edit(src/**)`, `read(.env)`, or a bare
    # tool name. Precedence: deny > ask > allow. Lists concatenate across layers.
    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    ask: list[str] = Field(default_factory=list)
    additional_dirs: list[str] = Field(default_factory=list)
    allow_bypass: bool = False  # `bypass` mode refuses to start unless this is true
    # What `ask` means when nobody can answer (headless runs, no UI attached).
    non_interactive: Literal["deny", "allow"] = "deny"
    plan_approval: Literal["ask", "auto", "deny"] = "ask"
    after_plan_mode: Literal["default", "accept_edits"] = (
        "accept_edits"  # mode once a plan is approved
    )


class BashSection(_Section):
    shell: str = "auto"  # auto | bash | sh | powershell | cmd | /path/to/shell
    timeout_seconds: int = Field(default=120, ge=1)
    max_timeout_seconds: int = Field(default=900, ge=1)
    max_output_chars: int = Field(default=30_000, ge=100)


class BrowserSection(_Section):
    enabled: bool = False  # needs `pip install playwright && playwright install chromium`
    headless: bool = True
    allowed_hosts: list[str] = Field(default_factory=list)  # empty = any host
    timeout_seconds: int = Field(default=30, ge=1)
    # A Playwright storage-state file holding an approved logged-in session (cookies,
    # local storage). Loaded on start; `browser save_session` writes one.
    storage_state: str | None = None


class NotebookSection(_Section):
    python: str | None = (
        None  # interpreter for cell execution (e.g. the project's venv); None = this one
    )
    cell_timeout_seconds: int = Field(default=120, ge=1)
    max_output_chars: int = Field(default=20_000, ge=100)


class ToolsSection(_Section):
    enabled: list[str] | None = None  # None = every registered tool
    disabled: list[str] = Field(default_factory=list)
    read_max_lines: int = Field(default=2000, ge=1)
    read_max_chars: int = Field(default=60_000, ge=100)
    max_file_bytes: int = Field(default=10_000_000, ge=1000)  # larger files are refused, not loaded
    max_line_chars: int = Field(default=2000, ge=50)  # longer lines are cut in read output
    grep_timeout_seconds: float = Field(default=20.0, gt=0)
    grep_max_file_bytes: int = Field(default=2_000_000, ge=1000)  # bigger files are skipped
    glob_max_files: int = Field(default=50_000, ge=100)  # walk budget for glob/grep
    # glob/grep skip what the project's .gitignore files exclude (pathspec, git semantics).
    respect_gitignore: bool = True
    # Refuse to overwrite or edit an existing file the model has not read this session.
    require_read_before_edit: bool = True
    grep_max_results: int = Field(default=200, ge=1)
    bash: BashSection = Field(default_factory=BashSection)
    browser: BrowserSection = Field(default_factory=BrowserSection)
    notebook: NotebookSection = Field(default_factory=NotebookSection)


class HookCommand(_Section):
    command: str
    matcher: str = "*"  # tool-name glob (tool/file/command events)
    when: str | None = None  # glob on the event target: the file path or the command line
    priority: int = 0  # lower runs first; ties keep configuration order
    timeout_seconds: int = Field(default=30, ge=1)
    # What a failure (exit code other than 0/2, timeout, missing command) means:
    # warn = report and continue, ignore = continue silently, block = treat as a veto.
    on_failure: Literal["warn", "ignore", "block"] = "warn"


class HooksSection(_Section):
    enabled: bool = True
    session_start: list[HookCommand] = Field(default_factory=list)
    user_prompt_submit: list[HookCommand] = Field(default_factory=list)
    pre_tool_use: list[HookCommand] = Field(default_factory=list)
    post_tool_use: list[HookCommand] = Field(default_factory=list)
    stop: list[HookCommand] = Field(default_factory=list)
    pre_compact: list[HookCommand] = Field(default_factory=list)
    session_end: list[HookCommand] = Field(default_factory=list)
    pre_file_edit: list[HookCommand] = Field(default_factory=list)
    post_file_edit: list[HookCommand] = Field(default_factory=list)
    pre_command: list[HookCommand] = Field(default_factory=list)
    post_command: list[HookCommand] = Field(default_factory=list)
    pre_task: list[HookCommand] = Field(
        default_factory=list
    )  # a user task (turn) or background task starts
    post_task: list[HookCommand] = Field(default_factory=list)  # ...and finishes, with its status
    on_error: list[HookCommand] = Field(default_factory=list)  # a tool fails or a turn errors


class ContextSection(_Section):
    window_tokens: int = Field(default=200_000, ge=1000)
    compact_at_fraction: float = Field(default=0.8, gt=0, le=1)
    keep_recent_messages: int = Field(default=6, ge=2)
    strategy: str = "llm_summary"  # a name in the compaction registry
    summary_max_tokens: int = Field(default=1500, ge=100)
    tool_result_stub_chars: int = Field(default=200, ge=20)


class MemorySection(_Section):
    filenames: list[str] = Field(default_factory=lambda: ["PRAXIS.md"])
    max_import_depth: int = Field(default=5, ge=0)
    max_chars: int = Field(default=40_000, ge=100)
    enabled: bool = True
    # When a tool touches a file, PRAXIS.md files in that file's folders (below the project
    # root) are loaded once and shown to the model: module-specific instructions.
    load_module_instructions: bool = True
    module_instructions_max_chars: int = Field(default=8000, ge=100)


class ScratchpadSection(_Section):
    """Persistent working notes that survive sessions (objectives, decisions, plans...)."""

    enabled: bool = True
    path: str = ".praxis/scratchpad.md"  # relative to the project; commit it or gitignore it
    sections: list[str] = Field(
        default_factory=lambda: [
            "Objectives",
            "Decisions",
            "Findings",
            "Plans",
            "Pending tasks",
            "Notes",
            "Session summaries",
        ]
    )
    auto_update: bool = True  # record approved plans, todo lists and compaction summaries
    include_in_prompt: bool = True
    max_prompt_chars: int = Field(default=4000, ge=200)
    max_items_per_section: int = Field(default=200, ge=1)
    max_item_chars: int = Field(default=2000, ge=20)


class CheckpointsSection(_Section):
    enabled: bool = True
    max_snapshots: int = Field(default=1000, ge=1)


class TasksSection(_Section):
    max_background: int = Field(default=8, ge=1)
    output_tail_chars: int = Field(default=8000, ge=100)


class SchedulerSection(_Section):
    enabled: bool = True
    timezone: str = "UTC"
    min_interval_seconds: float = Field(default=1.0, gt=0)  # floor for /loop


class PluginsSection(_Section):
    enabled: list[str] = Field(default_factory=list)  # empty = every installed plugin
    marketplaces: list[str] = Field(default_factory=list)  # paths or git URLs
    allow_code: bool = False  # python tools/hooks from plugins load only when true


class SkillsSection(_Section):
    enabled: bool = True
    extra_dirs: list[str] = Field(default_factory=list)
    disabled: list[str] = Field(default_factory=list)  # skill names to hide (also /skills disable)
    create_dir: str = ".praxis/skills"  # where skill_create writes, relative to the project
    # A new skill whose description overlaps an existing one at least this much is refused
    # as a duplicate (word-set Jaccard similarity).
    similarity_threshold: float = Field(default=0.6, gt=0, le=1)
    max_listed: int = Field(default=30, ge=1)  # most relevant skills shown in the prompt


class ProjectCommandsSection(_Section):
    """Project commands used by /test, /lint and /build (also read from PRAXIS.md if unset)."""

    test: str | None = None  # e.g. "pytest -q" or "npm test"
    lint: str | None = None
    build: str | None = None
    timeout_seconds: int = Field(default=900, ge=1)


class PlatformSection(_Section):
    """Connection to a Praxis platform API, used by the `praxis_platform` tool."""

    base_url: str | None = None  # e.g. http://127.0.0.1:8077 ; unset = tool not offered
    api_key_env: str = "PRAXIS_API_KEY"  # env var holding a platform API key (if auth is on)
    timeout_seconds: float = Field(default=60.0, gt=0)


class UiSection(_Section):
    color: bool = True
    show_tool_output_lines: int = Field(default=12, ge=0)
    prompt: str = "> "
    # Keep REPL input history in <home>/history (Up/Down, Ctrl+R) across sessions.
    history: bool = True


class ServerSection(_Section):
    host: str = "127.0.0.1"
    port: int = Field(default=8787, ge=0, le=65535)
    auth_token_env: str | None = None  # when set, requests need `Authorization: Bearer <token>`
    max_sessions: int = Field(default=64, ge=1)
    idle_ttl_seconds: int = Field(default=3600, ge=1)  # idle sessions are closed after this
    permission_timeout_seconds: int = Field(default=300, ge=1)  # unanswered asks are denied
    max_body_bytes: int = Field(default=1_000_000, ge=1000)
    allowed_cwd_roots: list[str] = Field(default_factory=list)  # empty = any directory


class Settings(_Section):
    home: str | None = None
    model: ModelSection = Field(default_factory=ModelSection)
    agent: AgentSection = Field(default_factory=AgentSection)
    permissions: PermissionsSection = Field(default_factory=PermissionsSection)
    tools: ToolsSection = Field(default_factory=ToolsSection)
    hooks: HooksSection = Field(default_factory=HooksSection)
    context: ContextSection = Field(default_factory=ContextSection)
    memory: MemorySection = Field(default_factory=MemorySection)
    checkpoints: CheckpointsSection = Field(default_factory=CheckpointsSection)
    scratchpad: ScratchpadSection = Field(default_factory=ScratchpadSection)
    tasks: TasksSection = Field(default_factory=TasksSection)
    scheduler: SchedulerSection = Field(default_factory=SchedulerSection)
    plugins: PluginsSection = Field(default_factory=PluginsSection)
    skills: SkillsSection = Field(default_factory=SkillsSection)
    commands: ProjectCommandsSection = Field(default_factory=ProjectCommandsSection)
    platform: PlatformSection = Field(default_factory=PlatformSection)
    ui: UiSection = Field(default_factory=UiSection)
    server: ServerSection = Field(default_factory=ServerSection)
