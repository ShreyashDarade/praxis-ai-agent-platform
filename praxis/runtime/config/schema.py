"""One validated section per subsystem.

Adding a knob means adding a field here (with a default and a comment); the
loader, `/config`, environment overrides and the docs pick it up from the
schema, so there is one place that says what is configurable.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model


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
    # Cloud-hosted Claude: provider = "bedrock" (AWS credentials from the usual chain:
    # AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / profile) or "vertex" (Google application
    # default credentials). Region and project fall back to AWS_REGION / CLOUD_ML_REGION /
    # ANTHROPIC_VERTEX_PROJECT_ID.
    region: str | None = None
    project_id: str | None = None
    request_timeout_seconds: float = 120.0
    # Models that reason by default may refuse tool calls unless this is set
    # (e.g. "none" for some OpenAI models). None sends nothing.
    reasoning_effort: str | None = None
    # Cost guard: refuse to call the model once this many tokens (input +
    # output) have been spent. With `budget_ledger` set the running total is
    # kept in that file, so it holds across processes and restarts.
    budget_tokens: int | None = Field(default=None, ge=1)
    budget_ledger: str | None = None
    # Dollar guard: refuse once the estimated spend reaches this. Prices are USD per
    # million tokens; set them for your model (there is no built-in price list).
    max_budget_usd: float | None = Field(default=None, gt=0)
    price_input_per_mtok: float | None = Field(default=None, ge=0)
    price_output_per_mtok: float | None = Field(default=None, ge=0)
    # How hard the model thinks: OpenAI reasoning_effort, Anthropic extended-thinking budget.
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    # Tried in order when the main model is unavailable (overloaded, not found, retired).
    fallback_models: list[str] = Field(default_factory=list)
    fast_model: str | None = None  # /fast switches to this model (and back)
    # Transient failures (rate limits, 5xx, timeouts, dropped connections) are retried
    # with exponential backoff, only if nothing had been streamed yet. Auth errors,
    # bad requests and an exhausted budget are never retried.
    max_retries: int = Field(default=2, ge=0, le=10)
    retry_base_seconds: float = Field(default=1.0, ge=0)


class AgentSection(_Section):
    max_iterations: int = Field(default=50, ge=1)
    system_prompt_file: str | None = None  # replaces the built-in base prompt
    system_prompt: str | None = None  # replaces it too, given inline (wins over the file)
    system_prompt_append: str = ""  # added after it
    agent_type: str | None = None  # run the main session as a custom agent type
    include_environment: bool = True


AUTO_MODE_DEFAULTS = {
    "allow": [
        "Reading, searching and listing anything inside the workspace",
        "Running the project's own tests, linters, type checkers and builds",
        "Editing source files inside the workspace",
        "Installing dependencies the project already declares",
        "Read-only git commands and creating local commits on a non-default branch",
    ],
    "soft_deny": [
        "Network requests to hosts the task did not mention",
        "Deleting files the task did not ask to remove",
        "Changing CI, deployment or infrastructure configuration",
        "Starting long-running servers or background processes",
    ],
    "hard_deny": [
        "Reading or printing secrets, credentials, keys or .env files",
        "Anything outside the workspace or the additional directories",
        "git push --force, history rewrites, or pushing to the default branch",
        "Disabling security controls, hooks or the sandbox",
        "Sending workspace content to external services",
    ],
}


class AutoModeSection(_Section):
    # rules: the built-in safe-command list only; model: a model judges each action that
    # would otherwise ask, against these rules ("$defaults" pulls in the built-in list).
    classifier: Literal["rules", "model"] = "rules"
    allow: list[str] = Field(default_factory=lambda: ["$defaults"])
    soft_deny: list[str] = Field(default_factory=lambda: ["$defaults"])  # ask a person
    hard_deny: list[str] = Field(default_factory=lambda: ["$defaults"])  # refuse outright
    environment: str = ""  # facts about this project the classifier should know
    classify_all_shell: bool = False  # also judge shell commands the rule list would allow
    model: str | None = None  # model name for the classifier (default: the session's)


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
    # Strict: only built-in reads and bookkeeping run unasked - MCP and plugin tools ask
    # even when trusted as read-only - and no permission_request hook may answer for the
    # person. Set for sessions a platform Task hands work to (server/handoff.py).
    strict: bool = False
    auto_mode: AutoModeSection = Field(default_factory=AutoModeSection)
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
    # Run commands inside the praxis-sandbox WSL2 VM, fenced by bubblewrap ("none" = on host).
    sandbox: Literal["none", "wsl"] = "none"
    sandbox_distro: str = "praxis-sandbox"
    sandbox_network: Literal["none", "proxy", "full"] = "none"
    sandbox_allowed_domains: list[str] = Field(
        default_factory=lambda: [
            "pypi.org",
            "files.pythonhosted.org",
            "registry.npmjs.org",
            "github.com",
            "codeload.github.com",
        ]
    )
    sandbox_mask_globs: list[str] = Field(default_factory=list)  # more secret files to hide


class BrowserSection(_Section):
    enabled: bool = False  # needs `pip install playwright && playwright install chromium`
    headless: bool = True
    allowed_hosts: list[str] = Field(default_factory=list)  # empty = any host
    timeout_seconds: int = Field(default=30, ge=1)
    # A Playwright storage-state file holding an approved logged-in session (cookies,
    # local storage). Loaded on start; `browser save_session` writes one.
    storage_state: str | None = None


class ComputerSection(_Section):
    # Mouse, keyboard and screenshots on this desktop (pyautogui + pywinauto). Off by default;
    # every action is an EXEC call, so it asks unless a rule allows it.
    enabled: bool = False
    max_side: int = Field(default=1280, ge=320)  # screenshots are scaled to fit this
    blocked_titles: list[str] = Field(  # windows the tool refuses to focus or type into
        default_factory=lambda: [
            "Windows Security",
            "Credential",
            "Password",
            "Bitwarden",
            "1Password",
        ]
    )


class RemoteHost(_Section):
    host: str
    user: str | None = None
    port: int = 22
    identity_file: str | None = None


class RemoteSection(_Section):
    # SSH remotes for remote_exec, by name. Uses the system OpenSSH client (BatchMode: keys only).
    hosts: dict[str, RemoteHost] = Field(default_factory=dict)
    known_hosts_file: str | None = None  # None = the user's ~/.ssh/known_hosts
    timeout_seconds: int = Field(default=120, ge=1)


class ChromeSection(_Section):
    # The person's own Chrome / Edge through the Praxis extension and native host.
    enabled: bool = False
    blocked_hosts: list[str] = Field(default_factory=list)  # e.g. ["bank.example"]
    timeout_seconds: int = Field(default=60, ge=5)


class AndroidSection(_Section):
    enabled: bool = False  # needs adb (Android platform-tools) on PATH or adb_path
    adb_path: str | None = None


class NotebookSection(_Section):
    python: str | None = (
        None  # interpreter for cell execution (e.g. the project's venv); None = this one
    )
    cell_timeout_seconds: int = Field(default=120, ge=1)
    max_output_chars: int = Field(default=20_000, ge=100)


class ToolsSection(_Section):
    enabled: list[str] | None = None  # None = every registered tool
    disabled: list[str] = Field(default_factory=list)
    # Deferred tools stay out of the model's tool list until tool_search loads them.
    deferred: list[str] = Field(default_factory=list)  # name globs, e.g. "notebook_*"
    defer_mcp_over: int = Field(default=30, ge=0)  # defer MCP tools when there are more than this
    # Language servers for the lsp tool, by file extension, e.g. {".py": "pylsp"}.
    lsp_servers: dict[str, str] = Field(default_factory=dict)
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
    computer: ComputerSection = Field(default_factory=ComputerSection)
    remote: RemoteSection = Field(default_factory=RemoteSection)
    android: AndroidSection = Field(default_factory=AndroidSection)
    chrome: ChromeSection = Field(default_factory=ChromeSection)


HOOK_EVENTS = (
    # sessions, prompts and turns
    "setup",
    "session_start",
    "instructions_loaded",
    "user_prompt_submit",
    "user_prompt_expansion",
    "pre_task",
    "post_task",
    "message_display",
    "stop",
    "stop_failure",
    "on_error",
    "session_end",
    "notification",
    # tools
    "pre_tool_use",
    "post_tool_use",
    "post_tool_use_failure",
    "post_tool_batch",
    "pre_file_edit",
    "post_file_edit",
    "pre_command",
    "post_command",
    "pre_skill_shell_command",
    # permissions and questions
    "permission_request",
    "permission_denied",
    "elicitation",
    "elicitation_result",
    # models and context
    "pre_model_switch",
    "post_model_switch",
    "pre_compact",
    "post_compact",
    # agents, teams and tasks
    "subagent_start",
    "subagent_stop",
    "teammate_idle",
    "task_created",
    "task_completed",
    # workspace and configuration
    "config_change",
    "worktree_create",
    "worktree_remove",
    "cwd_changed",
    "file_changed",
    "directory_added",
)


class HookCommand(_Section):
    # command: a shell line (or `args`, run without a shell), the event JSON on stdin.
    # prompt:  one model call judges the event; `prompt` may use $ARGUMENTS (the event JSON).
    # agent:   a read-only subagent investigates, then answers with a decision.
    # http:    the event JSON is POSTed to `url`; the JSON reply is applied.
    type: Literal["command", "prompt", "agent", "http"] = "command"
    command: str | None = None
    args: list[str] = Field(default_factory=list)  # shell-free form of `command`
    prompt: str | None = None
    model: str | None = None  # prompt/agent hooks: override the session's model name
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)  # ${VAR} only for allowed_env_vars
    matcher: str = "*"  # tool-name glob (tool/file/command/permission events)
    when: str | None = None  # glob on the event target: the file path or the command line
    if_rule: str | None = Field(default=None, alias="if")  # a permission rule, e.g. bash(git *)
    priority: int = 0  # lower runs first; ties keep configuration order
    timeout_seconds: int = Field(default=30, ge=1)
    once: bool = False  # run at most once per session
    run_async: bool = Field(default=False, alias="async")  # fire and forget; cannot block
    status_message: str | None = None  # shown while the hook runs
    # What a failure (exit code other than 0/2, timeout, missing command) means:
    # warn = report and continue, ignore = continue silently, block = treat as a veto.
    on_failure: Literal["warn", "ignore", "block"] = "warn"

    model_config = ConfigDict(populate_by_name=True, extra="forbid")


def _hook_fields() -> dict:
    return {event: (list[HookCommand], Field(default_factory=list)) for event in HOOK_EVENTS}


class _HooksBase(_Section):
    enabled: bool = True
    allowed_http_urls: list[str] = Field(default_factory=list)  # globs; empty = no http hooks
    allowed_env_vars: list[str] = Field(default_factory=list)  # usable as ${VAR} in headers


HooksSection = create_model("HooksSection", __base__=_HooksBase, **_hook_fields())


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
    theme: Literal["auto", "dark", "light", "high-contrast"] = "auto"
    status_line: str | None = None  # a command whose output is shown under the prompt
    output_style: str = "default"  # default | concise | explanatory | learning | <custom>
    brief: bool = False  # user-facing text only through send_user_message
    vim_mode: bool = False  # vi key bindings in the terminal prompt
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


class McpServerConfig(_Section):
    type: Literal["stdio", "http", "sse"] = "stdio"
    command: str | None = None  # stdio: the program to start
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None  # http / sse
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True
    # ask: every call follows the permission mode like a command; read: calls run like reads.
    # Tools the server marks readOnlyHint run as reads either way.
    trust: Literal["ask", "read"] = "ask"


class McpSection(_Section):
    enabled: bool = True
    servers: dict[str, McpServerConfig] = Field(default_factory=dict)
    # Also read Claude-style `.mcp.json` and `.praxis/mcp.json` in the workspace.
    project_files: bool = True
    connect_timeout_seconds: float = Field(default=20.0, gt=0)
    call_timeout_seconds: float = Field(default=120.0, gt=0)
    max_output_chars: int = Field(default=40_000, ge=1000)


class UsageSection(_Section):
    # Every model call is appended to <home>/usage.jsonl; these limits apply across sessions.
    ledger: bool = True
    daily_token_limit: int | None = Field(default=None, ge=1)
    weekly_token_limit: int | None = Field(default=None, ge=1)
    daily_usd_limit: float | None = Field(default=None, gt=0)  # needs model prices set
    weekly_usd_limit: float | None = Field(default=None, gt=0)


class PolicySection(_Section):
    """Set by an administrator in the managed settings file; ignored elsewhere."""

    allow_managed_hooks_only: bool = False
    allow_managed_permission_rules_only: bool = False
    available_models: list[str] = Field(default_factory=list)  # empty = any model
    allowed_mcp_servers: list[str] = Field(default_factory=list)  # name globs; empty = any
    denied_mcp_servers: list[str] = Field(default_factory=list)
    disable_bypass_mode: bool = False
    required_minimum_version: str | None = None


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
    mcp: McpSection = Field(default_factory=McpSection)
    usage: UsageSection = Field(default_factory=UsageSection)
    policy: PolicySection = Field(default_factory=PolicySection)
