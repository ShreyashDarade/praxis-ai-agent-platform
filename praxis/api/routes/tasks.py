# praxis/api/routes/tasks.py
"""Task lifecycle routes (spec §7, §8, §9, §14) - split out of
`praxis.api.main`, which still owns the `Orchestrator` singleton
(`container.get_orchestrator()`) every route here drives.

- `POST /intent`: ad-hoc ask -> a new `Task`.
- `POST /webhook/alert`: async incident trigger (spec §16.1 step 1),
  riding the identical `Orchestrator.start_task()` path `/intent` uses.
- `GET /tasks/{task_id}`: status/result, including the live checklist
  and any pending approval/clarification detail.
- `POST /tasks/{task_id}/approve`: resumes a mutating task paused on
  approval (spec §8's interrupt).
- `POST /tasks/{task_id}/clarify`: answers a pending
  `ClarificationRequest` and resumes (spec §8).
- `WS /tasks/{task_id}/stream`: live status/log stream.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Annotated, Any

import structlog
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from praxis.api import container
from praxis.api.dependencies import authorize_resource_or_404, require
from praxis.capabilities.execution_mode import ExecutionMode
from praxis.config import Settings
from praxis.core.events import task_event_bus, task_state_snapshot
from praxis.persistence.db import PostgresStore
from praxis.persistence.models import Task
from praxis.security.approval import ApprovalBindingError, ApprovalExpiredError
from praxis.security.audit import AuditLogger
from praxis.security.authentication import (
    AuthenticationError,
    authenticate_api_key,
    extract_credential,
)
from praxis.security.policy import Permission, PermissionDeniedError
from praxis.security.principal import SYSTEM_PRINCIPAL, Principal

router = APIRouter()
_route_logger = structlog.get_logger(__name__)


class IntentRequest(BaseModel):
    text: str = Field(min_length=1, max_length=100_000)

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value

    # Phase 11 (spec §16.2's literal example payload: `{"text": "...",
    # "connector": "customer-db"}`) - optional, forwarded verbatim to
    # `Orchestrator.start_task`'s own `connector_name` (see its
    # docstring for resolution/failure semantics).
    connector: str | None = None
    # Phase 13: which execution mode to run under. `execute` (the
    # default) is the historical behavior. `plan_only` stops after
    # planning; `dry_run` simulates without side effects; `read_only`
    # removes every mutating skill from the plan's reachable set
    # entirely (Prompt §8: "Plan mode must remove or deny mutating
    # tools, not merely tell the model not to use them").
    mode: ExecutionMode = ExecutionMode.EXECUTE


class ApproveRequest(BaseModel):
    approved: bool


class ClarifyRequest(BaseModel):
    answer: str


async def _submit(
    intent_text: str,
    *,
    principal: Principal,
    response: Response | None = None,
    connector_name: str | None = None,
    mode: ExecutionMode = ExecutionMode.EXECUTE,
    plan: list[dict[str, Any]] | None = None,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    """Runs a task inline (default) or enqueues it for a worker.

    `plan` runs those stored steps instead of planning (see `run_task_plan`).

    `inline` awaits the whole run inside the request, exactly as before.
    `queued` persists the task, enqueues it, and returns 202 immediately:
    request latency no longer includes LLM work, and the task survives an
    API restart because a worker (not this process) executes it.
    """

    settings = Settings()
    orchestrator = container.get_orchestrator()
    if settings.execution_mode != "queued":
        if plan:
            task_id = await orchestrator.create_task(
                intent_text,
                connector_name=connector_name,
                principal=principal,
                mode=mode,
                plan=plan,
                conversation_id=conversation_id,
            )
            await orchestrator.drive_task(task_id, principal=principal)
        else:
            task_id = await orchestrator.start_task(
                intent_text, connector_name=connector_name, principal=principal, mode=mode
            )
        return {"task_id": task_id}

    task_id = await orchestrator.create_task(
        intent_text,
        connector_name=connector_name,
        principal=principal,
        mode=mode,
        plan=plan,
        conversation_id=conversation_id,
    )
    await container.get_task_queue().enqueue(task_id, principal=principal)
    if response is not None:
        response.status_code = 202
    return {"task_id": task_id, "status": "queued"}


@router.post("/intent", status_code=201)
async def create_intent(
    body: IntentRequest,
    principal: Annotated[Principal, Depends(require(Permission.TASK_CREATE))],
    response: Response,
) -> dict[str, Any]:
    """Ad-hoc ask -> a new `Task`, run through the Orchestrator (spec §14)."""
    return await _submit(
        body.text,
        principal=principal,
        response=response,
        connector_name=body.connector,
        mode=body.mode,
    )


@router.post("/webhook/alert", status_code=201)
async def webhook_alert(request: Request) -> dict[str, Any]:
    """Async incident trigger (spec §14; spec §16.1 step 1: "Alertmanager
    fires -> `POST /webhook/alert` -> API creates a `Task` ..., assigns
    `correlation_id`, logs the event").

    Rides the *identical* `Orchestrator.start_task()` path `/intent`
    above already uses - same `Task` creation, same `correlation_id`
    assignment, same `task_started` logging - never a parallel "webhook
    task" system (spec §7's "rides the identical Orchestrator path"
    principle for a scheduled trigger, generalized here to a webhook
    trigger: both just have to produce an `intent_text` string, then
    hand it to the one real path).

    The body is read and validated by hand (a plain `Request`, not a
    pydantic model) rather than via FastAPI's usual declarative body
    parsing, specifically so *every* malformed shape - missing `alerts`,
    an empty list, invalid JSON, wrong field types - comes back as a
    clear `400` (spec: "not a silent no-op or a 500"), rather than
    pydantic's usual `422` for a schema mismatch or an unhandled `500`
    for, say, `.json()` failing on a non-JSON body.

    Real Alertmanager webhook payloads batch multiple alerts into one
    call (`{"alerts": [...]}`, alongside fields this MVP has no use for
    - `version`, `groupKey`, `receiver`, `groupLabels`, ...). This
    handler deliberately turns only the *first* alert in the batch into
    one `Task`, rather than either (a) silently dropping the rest, or
    (b) fanning out one `Task` per alert - a single, reasonable MVP
    choice, not a full multi-alert dispatcher; a later phase's natural
    extension point is right here, with no change to how any one alert
    becomes an `Intent`.
    """
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001 - an unparseable body is a 400, not a 500
        raise HTTPException(status_code=400, detail=f"invalid JSON body: {exc}") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="webhook payload must be a JSON object")

    alerts = payload.get("alerts")
    if not isinstance(alerts, list) or not alerts:
        raise HTTPException(
            status_code=400, detail="webhook payload must include a non-empty 'alerts' list"
        )

    alert = alerts[0]
    if not isinstance(alert, dict):
        raise HTTPException(status_code=400, detail="each entry in 'alerts' must be a JSON object")

    labels = alert.get("labels")
    labels = labels if isinstance(labels, dict) else {}
    annotations = alert.get("annotations")
    annotations = annotations if isinstance(annotations, dict) else {}

    alertname = labels.get("alertname") or "unknown_alert"
    summary = annotations.get("summary") or annotations.get("description") or "no summary provided"
    intent_text = f"Investigate alert '{alertname}': {summary}"

    # Runs as the system principal in the default tenant: an inbound
    # Alertmanager webhook carries no user identity by design (it is a
    # machine-to-machine trigger, authenticated at the network/ingress
    # layer). Attributing it to a real user would be a lie in the audit
    # trail; attributing it to `system` is the truth.
    return await _submit(intent_text, principal=SYSTEM_PRINCIPAL)


_TASK_STATUSES = (
    "pending",
    "planning",
    "running",
    "awaiting_approval",
    "awaiting_clarification",
    "completed",
    "failed",
    "cancelled",
)


@router.get("/tasks")
async def list_tasks(
    principal: Annotated[Principal, Depends(require(Permission.TASK_READ))],
    status: Annotated[str | None, Query(description="filter by task status")] = None,
    conversation_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    """The caller's tenant's tasks, newest first (summary rows only; the
    full state is `GET /tasks/{task_id}`)."""
    if status is not None and status not in _TASK_STATUSES:
        raise HTTPException(status_code=422, detail=f"status must be one of {list(_TASK_STATUSES)}")
    query = select(Task).where(Task.tenant_id == principal.tenant_id)
    if status is not None:
        query = query.where(Task.status == status)
    if conversation_id is not None:
        query = query.where(Task.conversation_id == conversation_id)
    query = query.order_by(Task.created_at.desc()).limit(limit)
    store = PostgresStore(Settings())
    try:
        async with store.session() as session:
            rows = (await session.execute(query)).scalars().all()
    finally:
        await store.dispose()
    return {
        "tasks": [
            {
                "id": t.id,
                "intent_text": t.intent_text,
                "status": t.status,
                "mode": t.mode,
                "conversation_id": t.conversation_id,
                "connector_name": t.connector_name,
                "awaiting": (t.pending_input or {}).get("kind") if t.pending_input else None,
                "created_at": t.created_at.isoformat() if t.created_at else None,
                "updated_at": t.updated_at.isoformat() if t.updated_at else None,
            }
            for t in rows
        ]
    }


@router.get("/tasks/{task_id}")
async def get_task(
    task_id: str,
    principal: Annotated[Principal, Depends(require(Permission.TASK_READ))],
) -> dict[str, Any]:
    """Task status/result, including the live checklist and any pending
    approval/clarification detail (spec §7, §9, §14).

    Tenant-isolated: a task belonging to another tenant is reported as
    404, never 403 (see `authorize_resource`'s own note on why).
    """
    settings = Settings()
    store = PostgresStore(settings)
    try:
        async with store.session() as session:
            task = await session.get(Task, task_id)
    finally:
        await store.dispose()

    task = await authorize_resource_or_404(
        principal,
        Permission.TASK_READ,
        resource_type="task",
        resource_id=task_id,
        record=task,
    )

    return {
        "id": task.id,
        "intent_text": task.intent_text,
        "conversation_id": task.conversation_id,
        "connector_name": task.connector_name,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
        "status": task.status,
        "mode": task.mode,
        "checklist": task.checklist,
        # The stored steps (skill and arguments); what "Run this plan" executes.
        "plan": task.plan or [],
        "pending_input": task.pending_input,
        "result": task.result,
        # Every attempt, each step as a claim with a verdict and its
        # evidence, the computed justification for each retry, the
        # completion gate's verdict, and the blocker if the harness
        # stopped. This is how a person learns WHY a task ended the
        # way it did, rather than only that it did.
        "ledger": task.ledger,
    }


@router.post("/tasks/{task_id}/approve")
async def approve_task(
    task_id: str,
    body: ApproveRequest,
    principal: Annotated[Principal, Depends(require(Permission.TASK_APPROVE))],
) -> dict[str, Any]:
    """Resumes a mutating task paused on approval (spec §8, §14 - the interrupt).

    The decision is recorded as an identity-bound `ApprovalRecord`
    (approver, tenant, exact action+args hash, expiry, idempotency key -
    `praxis.security.approval`) *before* anything executes, and the
    orchestrator re-verifies that binding against the args it is about
    to run. A replayed call resolves to the same record rather than
    authorizing a second execution.
    """
    settings = Settings()
    store = PostgresStore(settings)
    try:
        async with store.session() as session:
            task = await session.get(Task, task_id)
        task = await authorize_resource_or_404(
            principal,
            Permission.TASK_APPROVE,
            resource_type="task",
            resource_id=task_id,
            record=task,
        )
    finally:
        await store.dispose()

    orchestrator = container.get_orchestrator()
    try:
        await orchestrator.resume_after_approval(task_id, body.approved, principal=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ApprovalExpiredError as exc:
        # The approval window closed - a state conflict, not a bad
        # request: the caller did nothing wrong, the world moved on.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ApprovalBindingError as exc:
        # The plan's arguments changed after a human approved them.
        # Refusing with 409 (not executing "close enough") is the whole
        # point of binding the approval to the exact arguments.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionDeniedError as exc:
        # The step asks more of its approver than `task:approve` (e.g. a
        # Code hand-off needs `code:execute`).
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        # Not currently awaiting approval (wrong status, unknown to this
        # process, ...) - a conflict with the resource's current state,
        # not a missing resource or a bad request body.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"task_id": task_id}


async def _load_task(task_id: str, principal: Principal, permission: Permission) -> Task:
    """The task row, tenant-checked (another tenant's task is a 404)."""
    store = PostgresStore(Settings())
    try:
        async with store.session() as session:
            task = await session.get(Task, task_id)
    finally:
        await store.dispose()
    return await authorize_resource_or_404(
        principal, permission, resource_type="task", resource_id=task_id, record=task
    )


@router.post("/tasks/{task_id}/run", status_code=201)
async def run_task_plan(
    task_id: str,
    principal: Annotated[Principal, Depends(require(Permission.TASK_CREATE))],
    response: Response,
) -> dict[str, Any]:
    """Runs a finished task's plan as-is, in `execute` mode, as a new task.

    For a plan made in plan-only, dry-run or read-only mode: the person read what
    Praxis would do, and this does exactly that - no re-planning. Every mutating step
    still pauses for its own approval when it is reached.
    """
    from praxis.orchestration.state import runnable_plan

    source = await _load_task(task_id, principal, Permission.TASK_READ)
    try:
        plan = runnable_plan(status=source.status, mode=source.mode, plan=source.plan)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    result = await _submit(
        source.intent_text,
        principal=principal,
        response=response,
        connector_name=source.connector_name,
        mode=ExecutionMode.EXECUTE,
        plan=plan,
        conversation_id=source.conversation_id,
    )
    return {**result, "source_task_id": task_id}


class HandoffAnswer(BaseModel):
    allow: bool
    # For a question: question text -> chosen label(s) or the person's own words.
    answers: dict[str, str | list[str]] | None = None


@router.get("/tasks/{task_id}/handoff", dependencies=[Depends(require(Permission.CODE_EXECUTE))])
async def get_task_handoff(
    task_id: str,
    principal: Annotated[Principal, Depends(require(Permission.TASK_READ))],
) -> dict[str, Any]:
    """The Code session a `run_in_code_session` step started, and what it is asking.

    Lets the Tasks page show the session's own permission prompts (and answer them)
    while the step runs, instead of sending the person to look for the session.
    """
    from praxis.runtime.server import handoff

    await _load_task(task_id, principal, Permission.TASK_READ)
    started = handoff.for_task(task_id)
    if not started:
        raise HTTPException(status_code=404, detail="this task has not handed anything to Code")
    latest = started[-1]
    return {
        "task_id": task_id,
        "session_id": latest.session_id,
        "sessions": [h.session_id for h in started],
        "turn": handoff.turn_state(latest),
        "pending": handoff.pending_for_task(task_id),
    }


@router.post(
    "/tasks/{task_id}/handoff/permissions/{request_id}",
    dependencies=[Depends(require(Permission.CODE_EXECUTE))],
)
async def answer_task_handoff(
    task_id: str,
    request_id: str,
    body: HandoffAnswer,
    principal: Annotated[Principal, Depends(require(Permission.TASK_APPROVE))],
) -> dict[str, Any]:
    """Answers one permission request of the task's Code session (allow or deny)."""
    from praxis.runtime.server import handoff

    task = await _load_task(task_id, principal, Permission.TASK_APPROVE)
    try:
        asked = handoff.answer_for_task(task_id, request_id, allow=body.allow, answers=body.answers)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if asked is None:
        raise HTTPException(status_code=404, detail="no pending permission request with that id")
    # The answer has already taken effect; a failed audit write must not report otherwise.
    try:
        store = PostgresStore(Settings())
        try:
            await AuditLogger(store).record(
                principal=principal,
                action="code:permission",
                resource_type="task",
                resource_id=task_id,
                decision="allowed" if body.allow else "denied",
                reason=f"{asked.get('tool')}: {asked.get('description') or asked.get('target')}",
                detail={"session_id": asked.get("session_id"), "request": asked},
                correlation_id=task.correlation_id,
            )
        finally:
            await store.dispose()
    except Exception as exc:  # noqa: BLE001 - see above
        _route_logger.warning("handoff_answer_audit_failed", task_id=task_id, error=str(exc))
    return {"ok": True}


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    principal: Annotated[Principal, Depends(require(Permission.TASK_CANCEL))],
) -> dict[str, Any]:
    """Cancels a running or paused task (Prompt §1's "agent interruption,
    cancellation").

    Cancellation is *cooperative and propagating*: the orchestrator sets
    a cancellation flag the running step loop checks between steps,
    cancels any in-flight asyncio work for this task, and marks every
    descendant task cancelled too (see
    `praxis.orchestration.orchestrator.Orchestrator.cancel_task`). A step already
    mid-execution is allowed to finish rather than being killed
    mid-write - a half-applied external mutation would be far worse
    than one extra completed step.
    """
    settings = Settings()
    store = PostgresStore(settings)
    try:
        async with store.session() as session:
            task = await session.get(Task, task_id)
        task = await authorize_resource_or_404(
            principal,
            Permission.TASK_CANCEL,
            resource_type="task",
            resource_id=task_id,
            record=task,
        )
    finally:
        await store.dispose()

    orchestrator = container.get_orchestrator()
    try:
        cancelled = await orchestrator.cancel_task(task_id, principal=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"task_id": task_id, "cancelled": cancelled}


@router.post("/tasks/{task_id}/clarify")
async def clarify_task(
    task_id: str,
    body: ClarifyRequest,
    principal: Annotated[Principal, Depends(require(Permission.TASK_APPROVE))],
) -> dict[str, Any]:
    """Answers a pending `ClarificationRequest` and resumes (spec §8, §14).

    Nothing in this phase's scope ever raises a `ClarificationRequest`
    (no Planner-side clarification logic is required yet - see the
    phase brief's scope note): this endpoint is still a real,
    contract-correct implementation rather than an omission - it
    validates the task exists and is genuinely `awaiting_clarification`
    before doing anything, exactly like `approve_task` above. It simply
    has no caller in this phase that ever reaches that state, so its
    "success" path (clearing the pause and recording the answer) stays
    real but untested-via-a-live-caller until a later phase's Planner/
    Factory actually raises one.
    """
    settings = Settings()
    store = PostgresStore(settings)
    try:
        async with store.session() as session:
            task = await session.get(Task, task_id)
            task = await authorize_resource_or_404(
                principal,
                Permission.TASK_APPROVE,
                resource_type="task",
                resource_id=task_id,
                record=task,
            )
            if task.status != "awaiting_clarification":
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"task '{task_id}' is not awaiting clarification (status: '{task.status}')"
                    ),
                )
            task.pending_input = None
            task.status = "running"
            task.result = {**(task.result or {}), "clarification_answer": body.answer}
            await session.commit()
    finally:
        await store.dispose()
    return {"task_id": task_id}


# A task in either of these is done, for good, no further event will
# ever be published for it (`Orchestrator._advance`/`_process_level`/
# `_synthesize_missing_skill`/`resume_after_approval` - see
# praxis/orchestration/orchestrator.py) - the one condition `stream_task` below
# uses to know when to stop forwarding events and close the socket.
_TERMINAL_TASK_STATUSES = {"completed", "failed", "cancelled"}


@router.websocket("/tasks/{task_id}/stream")
async def stream_task(websocket: WebSocket, task_id: str) -> None:
    """Live status/log stream (spec §14: "including checklist item
    transitions and any new `ClarificationRequest` the instant it's
    raised").

    Every message this sends - the very first one included - is
    `praxis.core.events.task_state_snapshot`'s shape, identical to `GET
    /tasks/{task_id}`'s own response body above: a client renders a WS
    frame with the exact same code it already uses for a polled `GET`.

    Sequence: reject immediately (before ever accepting the handshake)
    if `task_id` doesn't exist - spec: "close with a clear error code/
    reason rather than hanging". Otherwise accept, subscribe to
    `task_event_bus`, *then* re-read the task's current durable state
    and send it (so a client connecting mid-task isn't left waiting for
    the next change), then forward every event `Orchestrator` publishes
    for this task - real state transitions, never a fake heartbeat -
    until one arrives in a terminal status, send that, and close
    cleanly.

    Subscribing *before* re-reading current state (rather than the
    other way round) closes a race that would otherwise be able to hang
    this route forever: if the task finished in the gap between the
    existence check and the subscribe call, subscribing first guarantees
    either the terminal event is already waiting in the queue, or the
    fresh read immediately below already shows the terminal status -
    never a subscribe that's too late to ever see one more event because
    the task was already done and nothing will ever publish again.
    """
    settings = Settings()
    store = PostgresStore(settings)
    try:
        # Authenticate before the handshake, the same way the HTTP
        # routes do. A WebSocket cannot carry a 401 body, so an
        # authentication failure closes with 4401 and a clear reason
        # rather than accepting and then hanging up.
        principal: Principal = SYSTEM_PRINCIPAL
        if settings.auth_enabled:
            # Browsers cannot set headers on a WebSocket, so the web console
            # sends the key as the second subprotocol: `["praxis", "<key>"]`.
            credential = extract_credential(
                websocket.headers.get("x-api-key"), websocket.headers.get("authorization")
            ) or _subprotocol_credential(websocket)
            try:
                principal = await authenticate_api_key(store, credential)
            except AuthenticationError:
                await websocket.close(code=4401, reason="authentication required")
                return

        async with store.session() as session:
            exists = await session.get(Task, task_id)
        # A task in another tenant is reported exactly like a missing
        # one (4404), never as a distinguishable "forbidden" - the same
        # no-cross-tenant-existence-leak rule the HTTP routes follow.
        if exists is None or exists.tenant_id != principal.tenant_id:
            await websocket.close(code=4404, reason=f"no task with id '{task_id}'")
            return

        await websocket.accept(subprotocol=_SUBPROTOCOL if _offers_subprotocol(websocket) else None)
        queue = task_event_bus.subscribe(task_id)
        # A task paused on `awaiting_approval`/`awaiting_clarification`
        # (spec §8) is real, but *not* terminal - this route must keep
        # the connection open across a pause exactly like it would
        # across any other in-progress state (more events may still
        # arrive, e.g. once someone calls `POST /tasks/{id}/approve`).
        # That means the loop below can be waiting on `queue.get()`
        # indefinitely with nothing else ever going to publish again in
        # this test/run - so a client-initiated disconnect must be
        # noticed concurrently, or this coroutine (and the `TestClient`
        # session waiting on it to finish) would hang forever. Hence the
        # second, concurrently-awaited task below, whose only job is to
        # notice `{"type": "websocket.disconnect"}` the moment it
        # arrives - this route never expects the client to *send*
        # anything meaningful of its own.
        disconnect_task = asyncio.ensure_future(_wait_for_client_disconnect(websocket))
        try:
            async with store.session() as session:
                task = await session.get(Task, task_id)
            assert task is not None  # just confirmed to exist, immediately above

            await websocket.send_json(task_state_snapshot(task))

            if task.status not in _TERMINAL_TASK_STATUSES:
                while True:
                    get_event = asyncio.ensure_future(queue.get())
                    done, _pending = await asyncio.wait(
                        {get_event, disconnect_task}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if disconnect_task in done:
                        get_event.cancel()
                        break
                    event = get_event.result()
                    await websocket.send_json(event)
                    if event["status"] in _TERMINAL_TASK_STATUSES:
                        break
        except WebSocketDisconnect:
            # The client hung up early - nothing left to stream to, and
            # nothing to clean up beyond the `finally` below.
            pass
        finally:
            if not disconnect_task.done():
                disconnect_task.cancel()
            task_event_bus.unsubscribe(task_id, queue)

        # Already closed (e.g. the client disconnected first, above) -
        # closing twice is a no-op, not an error worth surfacing.
        with contextlib.suppress(RuntimeError):
            await websocket.close(code=1000)
    finally:
        await store.dispose()


_SUBPROTOCOL = "praxis"


def _offered_subprotocols(websocket: WebSocket) -> list[str]:
    raw = websocket.headers.get("sec-websocket-protocol") or ""
    return [p.strip() for p in raw.split(",") if p.strip()]


def _offers_subprotocol(websocket: WebSocket) -> bool:
    return _SUBPROTOCOL in _offered_subprotocols(websocket)


def _subprotocol_credential(websocket: WebSocket) -> str | None:
    """The key a browser sent as `new WebSocket(url, ["praxis", key])`."""
    offered = _offered_subprotocols(websocket)
    if _SUBPROTOCOL not in offered:
        return None
    rest = [p for p in offered if p != _SUBPROTOCOL]
    return rest[0] if rest else None


async def _wait_for_client_disconnect(websocket: WebSocket) -> None:
    """Resolves the moment the client hangs up - the half of `stream_task`
    above's disconnect race that lets a still-paused (non-terminal) task's
    stream close promptly instead of blocking on `queue.get()` forever
    once nobody is listening any more."""
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
