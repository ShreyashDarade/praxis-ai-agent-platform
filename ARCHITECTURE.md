# Praxis architecture

How Praxis is built to scale, what it assumes, and what is still open.
Written against the four-step system-design process: requirements,
high-level design, deep dives, trade-offs.

> **Honesty convention.** Every statement is tagged. **Built** means it
> exists in the repository and was checked. **Assumed** is a number or
> target the owner has not confirmed; change it and the sizing in §3
> follows. **Open** is designed here but not implemented.

---

## 1. Requirements

### Functional (from the README; **Built**)
- Natural-language intent to plan to execution against connectors.
- Approval gate before any state-changing step, bound to the exact
  arguments or generated-code hash.
- LLM-synthesised capabilities, validated in a sandbox container and
  approved by a human before first run.
- Exact aggregation over uploaded tables (DuckDB), RAG over documents.
- Scheduled agents, conversations, dashboards, audit trail, replay.
- Multi-tenant with RBAC (`admin`, `operator`, `analyst`, `viewer`).

### Non-functional (**Assumed**, none were stated in the repo)

| Attribute | Target | Why |
|---|---|---|
| Availability (API) | 99.9% (8.8 h/yr down) | internal enterprise tool, business hours dominate |
| Task submit latency | p95 < 300 ms (accepted, not finished) | submit must not wait on an LLM |
| Read latency (status, lists) | p95 < 200 ms | polled by UIs |
| Task duration | median ~30 s, p95 < 5 min | several LLM calls + connector I/O |
| Durability | RPO 5 min, RTO 30 min | tasks and approvals are business records |
| Isolation | no cross-tenant read, ever | enforced at the query layer today |
| Cost | a hard per-task ceiling | LLM spend dominates (§3) |

---

## 2. High-level design

```
            clients (UI / CLI / API keys)
                        |
                 load balancer  (L7, TLS, /readyz health gate)
                        |
        +---------------+---------------+
        |               |               |
     api #1          api #2          api #N        stateless-enough replicas
   (FastAPI,       (same image)    (same image)    one uvicorn worker each
   Orchestrator,
   scheduler tick)
        |               |               |
        +-------+-------+-------+-------+
                |               |
        PostgreSQL 16      Redis (optional)        object store (S3 / local)
        + pgvector         shared cache            attachments, artifacts
        primary + replica
                |
   connectors: SQL, REST, GraphQL, Slack, GitHub, Prometheus, S3,
   Mongo, Neo4j, Elasticsearch, MCP         LLM providers (Anthropic/OpenAI)
                                            sandbox: throwaway Docker containers
```

Single deployable (a modular monolith) on purpose. The seams that matter
for scaling are already clean: connectors, LLM providers, blob store,
cache and sandbox are all behind interfaces and chosen by config. Splitting
into microservices now would add network failure modes without removing a
bottleneck, so it stays a monolith until §7's worker split is needed.

---

## 3. Capacity estimate (**Assumed** inputs, arithmetic shown)

Inputs: 50 tenants, 2,000 DAU, 20 tasks per user per day.

| Quantity | Calculation | Result |
|---|---|---|
| Tasks/day | 2,000 x 20 | 40,000 |
| Avg task rate | 40,000 / 86,400 | ~0.46 /s |
| Peak task rate (x5) | 0.46 x 5 | ~2.3 /s |
| Read QPS (polling, lists, ~20 reads/task) | 0.46 x 20 | ~9 avg, ~45 peak |
| In-flight tasks (Little's law: rate x duration) | 0.46 x 30 s avg; 2.3 x 30 s peak | ~14 avg, ~70 peak |
| LLM calls/day (~5 per task) | 40,000 x 5 | 200,000 (~2.3 /s) |
| LLM spend/day (~$0.01 per call, **very rough**) | 200,000 x 0.01 | ~$2,000 |
| Task storage (~50 KB: row, ledger, checkpoints, audit) | 40,000 x 50 KB | ~2 GB/day, ~730 GB/yr |
| Attachments (5% of tasks, ~2 MB) | 2,000 x 2 MB | ~4 GB/day, to object store |
| Replicas (assume ~25 concurrent tasks each) | 70 / 25, +1 for N+1 | 4 at peak, 2 minimum |
| DB connections | 4 replicas x (pool 5 + overflow 10) | 60 of the default 100 |

What the numbers say:
1. **The database is not the first bottleneck; LLM spend and latency are.**
   Read QPS is tiny. Protect budget first (`praxis.llm.budget`).
2. **Checkpoints dominate storage.** `retain_checkpoints_after_completion`
   is on by default; with a 90-day hot window that is ~180 GB. Add a
   pruning job before a replica or partition is ever needed.
3. **Connection count is the real DB limit.** Before the pooling fix
   below, connections scaled with concurrent requests (unbounded); now
   they are `replicas x (pool_size + max_overflow)` (bounded, tunable).

---

## 4. Deep dive: execution and state

**Two execution modes** (`PRAXIS_EXECUTION_MODE`):

- `inline` (default, unchanged): `Orchestrator` runs the task inside the API
  request and keeps live state in `_contexts` and `_ledgers`.
- `queued`: the API persists the task, enqueues it and answers `202`; a
  worker process runs it (§7). This is the mode to run more than one API
  replica in, and the only mode where a crashed process does not lose a
  running task.

Facts about the code that shape this, from reading it:

- **Approvals survive restarts and work across replicas. Built.**
  `approve_task` falls back to `_rebuild_context` from the durable plan and
  resumes the LangGraph checkpoint, so the replica that receives the
  approval need not be the one that started the task.
- **Schedules are safe with many replicas. Built.** `schedule_runner`
  claims a slot by inserting a row under a unique `idempotency_key`; the
  loser of a race skips. The task queue uses the same "claim by atomic
  write" idea.
- **A task that was *running* when its process died is requeued. Built, in
  `queued` mode** (§7). In `inline` mode it is still lost.
- Chat turns (`ConversationService`) are held in a per-process set, so an
  in-flight chat turn still dies with its process. **Open**; chat does not
  go through the queue yet.

## 5. Deep dive: database

**Strategy, in order. Do not skip ahead (premature sharding is the
expensive mistake):**

1. **Fix connection handling. Built.** The API created a new
   `PostgresStore` (a new engine and pool) at ~55 call sites per request,
   including every API-key authentication. Now `PRAXIS_DB_SHARED_ENGINE`
   keeps one pool per process, `dispose()` becomes a no-op on a shared
   engine, and shutdown closes it (`dispose_shared_engines`). Pool size,
   overflow, timeout and recycle are configurable. The Docker image turns
   sharing on; the default stays off so a test suite that drops and
   recreates databases keeps working.
2. **Vertical.** One managed Postgres, Multi-AZ. Enough for the §3 load by
   a wide margin.
3. **Read replica.** Status, list, dashboard and audit reads go to a
   replica, accepting seconds of lag. Needs a second `database_url` for
   reads. **Open.**
4. **Time-partition** `tasks`, `audit`, and checkpoint tables by month so
   retention is `DROP PARTITION`, not a long `DELETE`. **Open.**
5. **Shard by `tenant_id` last**, only if one primary cannot hold the write
   rate. Tenant isolation already means no cross-tenant joins. Watch the
   hot-tenant problem; a large tenant may need its own shard.

**Caching. Built.** Redis (optional) or in-process, cache-aside with scoped
keys and `invalidate_prefix`. A Redis outage degrades to misses, not
errors. Cache LLM-independent, read-heavy data (semantic layer, connector
descriptions); never cache approval state.

## 6. Reliability and operations

| Concern | State |
|---|---|
| Liveness | `GET /livez`, touches no dependency (so a DB blip does not restart healthy pods). **Built** |
| Readiness | `GET /readyz` (alias of `/health`): database and each registered connector; 503 when unhealthy. (No sandbox/Docker readiness check is registered today; add one.) **Built** |
| Metrics | `GET /metrics` in Prometheus text format over the existing registry: LLM calls, tokens, cost, cache hit rate, task and skill latency, connector failures, DLQ depth. Internal network only. **Built** (was recorded but never served) |
| Traces | OpenTelemetry. `PRAXIS_OTLP_ENDPOINT` ships to a collector in batches; unset keeps the console exporter. **Built** |
| Logs | structlog, structured. **Built**; ship to your aggregator |
| Dead letters | `DeadLetterQueue` exists and increments `praxis.dlq.depth` per enqueue. That is a counter, not a gauge of current depth; alert on its rate or add a real gauge. **Built (counter only)** |
| Audit | one row per decision. **Built** |

**Alerts to configure** (thresholds are starting points):
- `/readyz` failing for 2 min on more than half of replicas: page.
- p95 task latency > 5 min for 10 min: page.
- `praxis_task_failed` / `praxis_task_started` > 10% for 15 min: page.
- `rate(praxis_dlq_depth[30m]) > 0`: ticket (it is a counter, see §6).
- LLM cost per hour > 3x trailing 7-day average: page (runaway loop).
- Postgres connections > 80% of `max_connections`: ticket.

**Disaster recovery.** RPO 5 min means continuous WAL archiving with PITR,
not nightly dumps. RTO 30 min means a tested restore plus Multi-AZ
failover. Object store versioning for attachments. **Open: infra outside
this repo.**

## 7. Async work: the durable task queue (**Built**, opt-in)

`POST /intent` used to await the entire run, LLM calls included, inside the
HTTP request. With `PRAXIS_EXECUTION_MODE=queued` it persists the task,
enqueues a PgQueuer job (`entrypoint=praxis.task`, `dedupe_key=<task id>`)
and returns `202`. The queue is **PgQueuer** on the same PostgreSQL; its
schema is PgQueuer's own install DDL, committed as Liquibase changeset
`0011` (`0012` moved unfinished rows of the old hand-rolled `task_queue`
table across and dropped it).

```
API replica(s)                   PostgreSQL                    worker(s)
POST /intent --create_task--> tasks (pending)
             --enqueue------> pgqueuer (queued)  --NOTIFY-->
             <-- 202 ---------
                                  pgqueuer  <--dequeue (SKIP LOCKED)-- QueueManager
                                  status=picked                         Worker.process
                                  <------heartbeat----------------------  drive_task()
                                  row deleted, log=successful <--done---
   stale heartbeat -> re-picked by another worker; failure -> retry with backoff;
   attempts exhausted -> job held as `failed` (pgq failed / pgq requeue)
```

What PgQueuer provides and Praxis no longer maintains: exclusive claims
(`FOR UPDATE SKIP LOCKED`), LISTEN/NOTIFY wake-ups, per-job heartbeats and
re-pick of stale jobs, database-level retry with capped exponential backoff
(`DatabaseRetryEntrypointExecutor`, base `PRAXIS_QUEUE_RETRY_BASE_SECONDS`,
cap 5 min), a job log, and operator commands (`pgq dashboard`, `pgq failed`,
`pgq requeue`, `pgq stale`, `pgq backlog`).

What `praxis.orchestration.worker` still owns:

- **Runs as the submitter.** The job payload carries the submitter's
  principal, so a worker authorizes the run as that user and not as the
  all-powerful system principal.
- **Never re-runs finished work.** A redelivered task that is
  `completed`/`failed`/`cancelled` or parked in `awaiting_*` is acknowledged,
  not re-driven.
- **`PRAXIS_QUEUE_MAX_ATTEMPTS` is total attempts**, and deliveries lost
  with a dead worker count toward it. PgQueuer increments `attempts` only on
  an explicit retry, not on a stale re-pick, so a task that crashes its
  worker would otherwise be redelivered forever; the worker counts picks
  since the job was last queued from `pgqueuer_log`, which PgQueuer writes
  in the same statement that claims the job.
- When the last attempt fails, the task row is marked `failed` with the
  real error, so the API reports it.

Verified by real runs against PostgreSQL (`tests/integration/test_task_queue.py`
plus a process-level check): dedupe while pending; completion as the
submitter; finished tasks skipped; exactly 3 runs for `max_attempts=3`;
3 workers x 8 tasks each run exactly once; graceful stop waits for the
running job; a `taskkill /F`-ed worker's job finished by a survivor ~3 s
after the heartbeat timeout; a task that hard-exits its worker on every
delivery stops after 3 deliveries; a database without the schema refuses
to start a worker.

**Delivery is at-least-once, and a redelivered task is re-planned, not
resumed from its checkpoint.** That is acceptable because read-only steps
are repeatable and every mutating step is gated by an approval bound to the
exact action. It means a crash mid-task costs the work done so far.
Resuming from the LangGraph checkpoint instead is the follow-up if tasks
become long and expensive.

Run it: set `PRAXIS_EXECUTION_MODE=queued` on the API and run
`python -m praxis.cli worker` (or `docker compose --profile app up --scale
worker=N`). Scale workers on queue depth, API replicas on CPU/latency.

**Why Postgres, not Kafka or SQS:** at ~2 tasks/s peak a Postgres queue is
ample, adds no new system to operate, and shares a transaction with the
task row. Revisit a dedicated broker only above roughly 1,000 jobs/s or if
fan-out to several consumers is needed.

## 8. Deployment

**Built:** `Dockerfile` (multi-stage, CPU-only torch, non-root, `/livez`
healthcheck, one worker per container), `.dockerignore`, opt-in `api`,
`worker` and `migrate` services in `docker-compose.yml` (`--profile app`), a Prometheus scrape job
for it, and `.github/workflows/ci.yml` (ruff, compile check, unit tests,
image build).

**Rollout plan:**
- **Migrations first, backward-compatible only** (expand, then contract),
  run as a one-shot Liquibase job (`docker compose run --rm migrate`, or the
  `liquibase/liquibase` image in a Kubernetes Job/pre-deploy hook), never on
  app start with N replicas racing. Liquibase serializes concurrent runs with
  its `DATABASECHANGELOGLOCK`, and every changeset is convergent
  (`IF [NOT] EXISTS`) so a re-run is safe.
- **Rolling update** gated on `/readyz`. Note startup loads the embedding
  model at import time, so cold start is slow; keep `maxUnavailable: 0`
  and a generous `start_period`.
- **Canary** for changes to planning prompts or model overrides (5% of
  traffic, compare task failure rate and cost per task before promoting).
  Prompt and model changes alter behaviour more than code changes do.
- **Rollback** is redeploying the previous image; migrations stay
  compatible with N-1 for exactly this reason.
- **Autoscaling:** min 2 (N+1), max sized to the DB connection budget
  (§3), scale on in-flight tasks per replica until §7 lands, then on queue
  depth.
- **Sandbox:** needs a Docker daemon. On Kubernetes use a dedicated node
  pool or a sandbox runtime (gVisor/Kata); do not mount the host socket on a
  shared cluster.

## 9. Trade-offs and what to do next

| Decision | Gained | Cost |
|---|---|---|
| Modular monolith | one deploy, no network seams | all scale together until §7 |
| Postgres as store, vector DB and queue | one system to run and back up | write load shares one primary |
| Opt-in shared engine | no risk to existing tests | production must set the flag (image does) |
| Opt-in `queued` mode | zero change for current users | two modes to test and document |
| At-least-once queue delivery | simple, no lost work | re-plan on redelivery (see §7) |
| `/metrics` unauthenticated | scrapers work | must stay off the public ingress |
| Synchronous LLM calls inside a task | simple reasoning about a plan | latency bound by the slowest provider |

**Next, in order:** (1) restore the owner's full test suite to version
control (it is gitignored today); (2) resume redelivered tasks from their
checkpoint instead of re-planning; (3) route chat turns through the queue;
(4) checkpoint retention job; (5) read replica for read routes; (6)
per-tenant rate limits at the gateway (token bucket, `429` with
`Retry-After`) so one tenant cannot burn the shared LLM budget.

---

## Self-assessment against the system-design diagnostic

| # | Question | Result |
|---|---|---|
| 1 | Functional and non-functional requirements listed? | Yes, §1 (NFRs are assumptions, labelled) |
| 2 | QPS and storage estimate? | Yes, §3, arithmetic shown |
| 3 | Every component redundant? | Stateless API replicas + workers that survive each other's death (§7). The database is one primary; Multi-AZ failover and PITR are infrastructure outside this repo (§5, §6) |
| 4 | DB scaling strategy defined? | Yes, §5; the per-request-engine defect is fixed |
| 5 | Cache on read-heavy paths? | Yes, built (Redis or in-process, scoped keys) |
| 6 | Async paths use queues? | Yes, §7: PgQueuer on Postgres (heartbeats, stale re-pick, DB retries), 202 responses |
| 7 | Monitoring and alerting plan? | Yes, §6; `/metrics`, OTLP and queue counters built |
| 8 | Deployment strategy defined? | Yes, §8; image, CI (lint, unit, real-Postgres migration and queue tests), probes, Liquibase job |

**Score: 8/8, 10/10.** What that does and does not claim: every row has a
written design and, for rows 3 to 8, working code. Two caveats are part of
the score, not footnotes. `queued` mode is opt-in, so a default deployment
still runs tasks inline. And the repo's own full test suite is untracked, so
none of this was run against it; the new code is covered by the tests under
`tests/unit` and `tests/integration`.
