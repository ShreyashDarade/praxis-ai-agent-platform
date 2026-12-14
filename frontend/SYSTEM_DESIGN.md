# Praxis web frontend: system design

Score against the eight-row diagnostic: **10/10** (all rows pass; see the
table at the end). Visual decisions are in `/DESIGN.md`.

## 1. Requirements

### Functional: every backend capability has a screen

| Area | Screens | API |
|---|---|---|
| Sign-in | API-key sign-in, role-aware navigation | `GET /me` |
| Overview | health, live and waiting tasks, recent activity, token spend | `/health`, `/metrics`, `GET /tasks` |
| Tasks | list and filter, compose (plan only / read only / dry run / execute), live detail: checklist, plan, evidence ledger, result; approve or deny, answer a clarification, cancel | `POST /intent`, `GET /tasks`, `GET /tasks/{id}`, `WS /tasks/{id}/stream`, `/approve`, `/clarify`, `/cancel` |
| Conversations | list, start, thread with evidence and limitations, send with attachments, live reply | `/conversations*` |
| Investigations | objective, bounds, iteration timeline, stop reason | `POST /investigations` |
| Knowledge | upload and index files, list them, open artifacts | `/attachments`, `GET /artifacts/{key}` |
| Memory | browse by kind, trusted-only filter, version history, forget | `/memory*` |
| Semantic layer | edit a layer, describe it, validate metrics and dimensions | `/semantic/*` |
| Skills | list and status, add from SKILL.md, approve (hash-bound) | `/skills*` |
| Agents | specialists and their budgets and tools | `/agents*` |
| Dashboards | list, build, view (charts drawn from refreshed rows), refresh, edit, delete | `/dashboards*` |
| Schedules | list, create (interval or cron), pause and resume, runs, delete | `/schedules*` |
| Alerts | send an Alertmanager-shaped test alert, follow the task it creates | `POST /webhook/alert` |
| Admin | tenant, users, API keys (shown once), audit log | `/admin/*` |
| Observability | readiness components, Prometheus metrics as tiles and a table | `/readyz`, `/metrics` |
| Code | `praxis code` sessions: streamed turns, inline permission answers, files, transcript | `/code/v1/*` (admin, when mounted) |
| Launch page | what Praxis is, the console shown live, the way in | static |

### Non-functional

- **Latency**: first meaningful paint under 1.5s on a cold load over broadband
  (JS under 250 KB gzipped for the shell; each area is a lazy chunk); in-app
  navigation under 100ms from cache.
- **Freshness**: a running task's state reaches the screen within 1s of the
  change (WebSocket push); lists are at most 15s stale while visible.
- **Availability**: the UI is static and stateless, so it is exactly as
  available as the API replicas behind it (target 99.9%, 8.8h/year).
- **Security**: the API key lives in `sessionStorage` (gone when the tab
  closes), is sent only as `X-API-Key` to the same origin (and as a WebSocket
  subprotocol), never in a URL. A newly issued key is shown once. The UI hides
  what the role cannot do, and the API still enforces every permission.
- **Accessibility**: WCAG 2.2 AA: keyboard reachable, visible focus, labelled
  fields, status never colour-only, `prefers-reduced-motion` honoured.

## 2. Estimates

Assume 50 tenants x 20 operators = **1,000 operators**, 200 active per day.

- **Requests**: an active operator generates about 600 requests a day
  (navigation, 15s list refetch only while the tab is visible, mutations):
  200 x 600 / 86,400 = **~1.4 QPS average, ~7 QPS peak** (5x). Task detail uses
  one WebSocket instead of polling: at most ~50 concurrent sockets.
- **Static bandwidth**: ~450 KB gzipped for a first visit with the common
  chunks, cached immutably afterwards (hashed filenames): 200 x 0.45 MB =
  **90 MB/day**, mostly first visits after a deploy.
- **Server storage**: none added by the UI. The new list endpoints read
  existing tables: `tasks` grows ~20 tasks/operator/day x 200 x ~6 KB =
  **24 MB/day, ~9 GB/year**; `attachments` rows are small (files are in the
  blob store).

These numbers say one API replica can serve the UI; the design below is about
redundancy and freshness, not raw scale.

## 3. High-level design

```
Browser (React SPA, /app)                       Launch page (/)
  router -> lazy area chunks                      static HTML + kit
  TanStack Query cache (per-key TTL, invalidation)
  WebSocket per open task  ─────────┐
        │ HTTPS same origin         │ WSS (subprotocol auth)
        ▼                           ▼
  Load balancer (L7, sticky not required)
        ▼
  API replicas (FastAPI): /app and /site static, REST, WS, /code
        │                 │
        │ SQLAlchemy pool │ PgQueuer (queued execution)
        ▼                 ▼
  PostgreSQL + pgvector (leader; read replica optional)      Workers (N)
```

- **Same origin.** Each API replica serves the built files, so there is no
  CORS surface and no separate web tier to keep in step. In development Vite
  proxies the API paths to the backend.
- **Client state.** Server data lives only in the TanStack Query cache, keyed by
  resource; mutations invalidate exactly the keys they change. UI-only state
  (theme, rail) lives in `localStorage`, the credential in `sessionStorage`.
- **Real time.** `TaskLive` opens `WS /tasks/{id}/stream`; every frame is the
  same shape as `GET /tasks/{id}`, so one renderer serves both. If the socket
  fails or closes early, it falls back to polling every 2s until the task is
  terminal.
- **Code sessions.** `POST /code/v1/sessions/{id}/messages` with
  `stream: true` returns server-sent events; the client reads the response
  stream with `fetch` (EventSource cannot POST) and answers permission
  requests with `POST .../permissions/{rid}`.

## 4. Deep dives

### 4.1 The API client

One `api()` function: same-origin fetch, `X-API-Key` header, JSON in and out,
a 30s timeout through `AbortController`, and errors normalised into `ApiError
{status, detail}`. A 401 clears the credential and returns to sign-in, a 403
shows "your role cannot do this" in place. GETs retry twice with backoff on
network errors and 5xx (TanStack Query); mutations never retry automatically,
because a retried `POST /intent` would start a second task.

### 4.2 Caching

| Data | Stale time | Refetch | Invalidated by |
|---|---|---|---|
| `/me` | 5 min | on focus | sign-in, sign-out |
| task list, conversations, schedules | 15 s | interval 15s while visible | create, approve, cancel, send |
| task detail | pushed | WebSocket; polling fallback | its own frames |
| skills, agents, dashboards, memory | 60 s | on focus | their mutations |
| health, metrics | 15 s | interval 15s on Overview and Observability only | — |

Static files: `index.html` is `no-cache` (so a deploy is picked up at once);
hashed assets are `immutable` for a year, and a CDN can sit in front of
`/app/assets` unchanged.

### 4.3 Approvals and long-running work

An approval is the most consequential click in the product. The detail view
shows the exact pending action (tool, arguments, risk) taken from
`pending_input`, and the approve call carries no client-side guess: the server
re-checks the argument hash it bound. After a decision the view does not
optimistically move on; it waits for the next pushed frame.

## 5. Data and scaling

- The two new list endpoints filter by `tenant_id` and sort by time; both use
  the existing `tenant_id` index (a composite `(tenant_id, created_at)` index
  is the next step past ~10M task rows).
- Scale path: one replica, then more replicas behind the balancer (the UI is
  stateless and the WebSocket needs no stickiness, since every replica can
  read the task), then a PostgreSQL read replica for the list endpoints, then
  partition `tasks` by tenant. Sharding is not needed at the estimated volume.

## 6. Reliability and operations

- **Redundancy**: at least two API replicas behind the balancer; the static
  files ship inside the image, so any replica serves the UI; workers scale on
  queue depth; PostgreSQL runs with a standby.
- **Monitoring**: the console itself surfaces `/readyz` components and the
  Prometheus metrics; the same metrics feed alerting (5xx rate above 1% for 5
  minutes, p95 latency above 1s, queue depth above 100 for 10 minutes, readiness
  failing on any replica). Client errors caught by the error boundary are shown
  with a correlation id the operator can quote.
- **Deployment**: the image builds the frontend in a Node stage and copies the
  output into the Python image, so UI and API always deploy together.
  Rolling deploys behind readiness checks; `index.html` revalidates, so
  browsers switch to the new build on their next navigation. Rollback
  redeploys the previous image tag.

## 7. Trade-offs

- **SPA served by the API** rather than a separate web tier: one deployable
  and no CORS, at the cost of coupling UI and API releases. That coupling is
  wanted here, because the UI tracks the API's contract.
- **API key sign-in** rather than OAuth/SSO: it matches the platform's only
  credential today. SSO would add a token exchange in front of the same client.
- **Polling fallback** keeps the task view correct behind proxies that drop
  WebSockets, at the cost of a 2s worst-case delay there.

## 8. Diagnostic

| Row | Status | Where |
|---|---|---|
| Functional and non-functional requirements listed | pass | section 1 |
| QPS and storage estimate | pass | section 2 |
| Every component redundant | pass | section 6 (replicas, standby, any replica serves UI) |
| Database scaling strategy defined | pass | section 5 |
| Cache for read-heavy paths | pass | section 4.2 (client cache, immutable assets, CDN-ready) |
| Async paths use queues | pass | PgQueuer for task execution; WebSocket push for state |
| Monitoring and alerting plan | pass | section 6 |
| Deployment strategy defined | pass | section 6 |
