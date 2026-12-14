# Restructuring plan (Phase 2)

Written before any file was moved, from an import-graph analysis of the actual code
(186 modules, 518 top-level import edges, 22 deferred imports). Nothing here is a
template: every move answers a measured problem.

## What the analysis found

| Problem | Evidence |
|---|---|
| Hidden import cycle | `api/main.py` mounts the routers; `routes/attachments, conversations, health, tasks` and `cli.py` import `api.main` back *inside functions* to dodge the cycle |
| Package loop `core <-> agents` | `core.orchestrator/completion/risk_policy/execution_mode -> agents.*` and `agents.planner/answer/conversation/... -> core.*` |
| Package loop `core <-> memory` | `core.checkpoint/dead_letter/orchestrator/worker -> memory.*` and `memory.db/blob_store/... -> core.interfaces` |
| Inverted dependency | low-level `llm.catalogue -> agents.budget` |
| `core` means two things | foundational contracts (`interfaces`, `exceptions`, `events`, `execution_graph`, imported by 53 modules) mixed with high-level orchestration that needs `agents` |
| `agents` is a grab-bag | 22 modules: the capability framework, scheduling, and agent reasoning |
| `memory` is misnamed | 7 of its 8 modules are the database layer (ORM models, engine, blob/vector/graph stores); only `memory_types` is agent memory |
| Oversized files | `core/orchestrator.py` 2,001 lines (one 1,737-line class); `memory/models.py` 650 lines (every ORM model); `api/main.py` 594 lines (composition root + routing + singletons) |

## Target structure

```
praxis/
  core/            contracts only: interfaces, exceptions, events, execution_graph   (no praxis deps beyond itself)
  persistence/     database engine, ORM models (split by domain), blob/vector/graph stores
  memory/          typed agent memory (memory_types)
  llm/             catalogue, providers, prompts, budget
  capabilities/    the skill framework: skill, registry, manifest, procedure(s), toollink,
                   publication, synthesis, execution_mode, procedures/ (declarative SKILL.md)
  skills/          built-in skills (they use agents, connectors, ingestion) + their discovery
  agents/          reasoning: planner, critic, answer, conversation, investigator, policy,
                   delegation, contract, subagent, specialists/
  orchestration/   orchestrator (split), harness, graph_engine, checkpoint, completion,
                   risk_policy, task_queue, worker
  scheduling/      scheduler, schedules, runner, dead_letter
  api/             main (app + lifespan + routers), container (wiring/singletons), routes/
  runtime/         the interactive engineering environment (praxis-code), see praxis/runtime/README.md
  connectors/ ingestion/ security/ semantic/ analytics/ observability/ cache/ safety/ sandbox/ migrations/
```

Dependency direction after the move (enforced by a unit test):
`core <- persistence <- {llm, memory, security} <- capabilities <- agents <- skills <- orchestration <- scheduling <- api`.
Enforced by `tests/unit/test_architecture.py` (no package cycles, dependency-free `core`, no route importing `api.main`, no import of a name that was moved away).

## Moves

| # | Existing | New | Reason | Dependents to update | Compatibility |
|---|---|---|---|---|---|
| 1 | `core/orchestrator.py` | `orchestration/orchestrator.py` + `orchestration/{state,step_execution,approvals,episodes}.py` | breaks `core<->agents`; splits a 1,737-line class along its real clusters (step execution 320 lines, approval/resume 300, episodic memory 100) | 9 files | class name and public methods unchanged |
| 2 | `core/{harness,graph_engine,checkpoint,completion,risk_policy,task_queue,worker}.py` | `orchestration/` | orchestration, not contracts | 1-4 files each | none |
| 3 | `core/execution_mode.py` | `capabilities/execution_mode.py` | a policy over skill visibility | 5 | enum values unchanged (stored in `tasks.mode`) |
| 4 | `core/dead_letter.py` | `scheduling/dead_letter.py` | background-job failure store | 2 | none |
| 5 | `agents/{skill,skill_registry,procedure,procedure_registry,manifest,toollink,publication}.py` | `capabilities/` (`skill_registry` -> `registry`) | the capability framework is one cohesive unit | 1-20 each | none |
| 6 | `agents/capability_factory.py` | `capabilities/synthesis.py` | name says what it does | 8 + the synthesis prompt template | **generated skills import `praxis.capabilities.skill`** - prompt updated |
| 7 | `agents/skills/` | `skills/` (top-level), with `discover_skills()` moved into it | built-in skills USE agents (e.g. `delegate`), while the planner uses the framework: inside `capabilities/` they formed an `agents <-> capabilities` cycle (found by the architecture test after the first pass) | 10 | discovery path updated |
| 8 | `procedures/` | `capabilities/procedures/` | data that only the procedure loader reads | path constant | none |
| 9 | `agents/{scheduler,schedules,schedule_runner}.py` | `scheduling/` (`schedule_runner` -> `runner`) | scheduling is its own concern | 2-3 each | none |
| 10 | `agents/budget.py` | `llm/budget.py` | has no praxis imports; fixes `llm -> agents` inversion | 13 | none |
| 11 | `agents/loop.py` | `agents/investigator.py` | "loop" was ambiguous (it is the observe/decide/act investigator) | 2 | class name unchanged |
| 12 | `memory/{models,db,blob_store,s3_blob_store,graph_store,vector_store}.py` | `persistence/` | the database layer, not agent memory | ~30 each | ORM table names unchanged; schema unaffected |
| 13 | `memory/models.py` | `persistence/models/` package, one module per domain | 650-line file of unrelated tables | `persistence.models` keeps exporting every model | none |
| 14 | `api/main.py` | `api/main.py` (app, lifespan, routers) + `api/container.py` (singletons, health registry, wiring) | removes the routes<->main cycle: routes import `container` at module level | 5 routes + cli | `praxis.api.main:app` (uvicorn/Dockerfile) unchanged |

## Data and deployment compatibility

* **Persisted paths.** `skills.source_path` stores absolute paths of synthesized and quarantined
  code under `praxis/agents/skills/` and `praxis/agents/_quarantine/`. Liquibase changeset
  `0010-relocate-capability-paths` rewrites them to `praxis/skills/` and `praxis/_quarantine/`. Operators must move an existing (gitignored) quarantine
  folder the same way before starting the new version.
* **The owner's private test suite** (gitignored, not in the repository) imports old module
  paths and reaches into `api.main` singletons; it must be updated with the same mapping. No
  compatibility shims are left behind, by design.
* **No behaviour changes.** Moves and splits are mechanical; logic edits are limited to the three
  path constants above.

## Verification

1. `ruff` (undefined names, unused imports), `compileall`, and importing every module in the full
   dependency environment.
2. A unit test that enforces the dependency direction and rejects cycles.
3. The real backend: embedded PostgreSQL + Liquibase + uvicorn, with real HTTP calls through every
   route (Phase 14 report).

## Execution log

* 31 moves executed with `git mv` (history preserved), 126 files had references rewritten.
* Six `from <package> import <moved_module>` imports were invisible to both the rewrite and the
  linter; they were found with an AST scan and fixed, and `test_architecture.py` now rejects that
  pattern.
* The first pass left an `agents <-> capabilities <-> skills` cycle; resolved by making built-in
  skills a top-level package and moving their discovery into it (row 7).
* Splits: `persistence/models.py` -> 9 domain modules; `api/main.py` -> `main.py` + `container.py`;
  `Orchestrator` (1,737 lines) -> `orchestrator.py` (958) + `step_execution.py`, `approvals.py`,
  `episodes.py` (mixins over the same state) + `state.py` (shared types/helpers made public).

### Framework-first pass (2026-12-14)

Hand-rolled infrastructure replaced by established libraries where one fits; Praxis keeps only
the policy around it. Code already on a framework was left alone: the orchestrator's DAG,
interrupts and checkpoints (LangGraph), the sandbox executor (Docker SDK), scheduling (APScheduler).

| Area | Was | Now | Praxis still owns |
|---|---|---|---|
| Page text (`connectors/web/extract.py`) | BeautifulSoup `get_text` of the whole page | trafilatura main-content extraction (markdown, tables kept), BeautifulSoup fallback | content-type dispatch |
| Links | BeautifulSoup + `urljoin` | courlan extraction + normalisation (drops `utm_*`, fragments, non-web schemes) | exact-host restriction |
| robots.txt | `urllib.robotparser` (ignores `*`/`$` wildcards) | Protego | SSRF-guarded fetch, per-origin cache |
| Crawl | hand-written BFS, frontier, dedupe, depth | Crawlee `BasicCrawler` (`connectors/web/crawler.py`) | every request via `guarded_fetch`, robots per page, byte/time/page budgets |
| Search | raw httpx POST to Tavily | `tavily-python` SDK, errors mapped to `SearchProviderError` | provider interface |
| Connector retry | manual loop | tenacity `AsyncRetrying` | `ConnectorError` contract, logs |
| Task queue | `task_queue` table, claim/lease/heartbeat/reaper SQL | PgQueuer (Liquibase `0011`, `0012` migrates and drops the old table) | submitter principal, skip finished tasks, lost-delivery bound |
| Config toggles | hand-parsed env booleans in 4 skills | pydantic-settings (`WebToolsSettings`, `SandboxSettings`) | — |
| Scratchpad names | hand-written checks | pathvalidate (`platform="universal"`) + resolve/containment | quotas |

Defects found by real runs during the pass and fixed: courlan keeps `#fragment` unless normalised
(pages crawled twice); Crawlee's `max_requests_per_crawl` overshoots under concurrency (hard cap
added); PgQueuer does not count stale re-picks as attempts (bounded via `pgqueuer_log`); on Windows
a scratchpad name like `out.txt:x` wrote an NTFS alternate data stream invisible to the quota
(rejected now); dashboards accepted a negative `refresh_interval_seconds` (now 60..86400).
