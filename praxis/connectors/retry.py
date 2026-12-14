# praxis/connectors/retry.py
"""Bounded retry for a real `Connector` call (spec §12: `ConnectorError`
- "a connector call fails; caught at the connector wrapper, logged,
bounded retry, then surfaced as a step failure").

`call_with_retry` is that wrapper. The retry mechanics (attempt limit,
wait, per-attempt hook) are tenacity's; this function adds the
connector-specific parts: a structured log line per failed attempt and a
`ConnectorError` carrying the last real error once attempts run out.

Wired into the one real `Connector` call site that exists outside a
connector's own implementation today:
`praxis.capabilities.synthesis.CapabilityFactory._connector_schema`'s
`connector.describe()` call. This phase's other candidate call site,
`praxis.skills.retrieve_documents.RetrieveDocumentsSkill`, was
checked directly and goes through `praxis.ingestion.pipeline.retrieve`
against a `VectorStore`, never a `Connector` - there is genuinely
nothing to wire there today. This module stays real, usable
infrastructure for whichever future connector-calling skill needs it
next, not speculative code guessing at a call site that doesn't exist.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TypeVar

import structlog
from tenacity import AsyncRetrying, RetryCallState, RetryError, stop_after_attempt, wait_fixed

from praxis.connectors.errors import describe_exception
from praxis.core.exceptions import ConnectorError

T = TypeVar("T")

_logger = structlog.get_logger(__name__)

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RETRY_DELAY_SECONDS = 0.0


async def call_with_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    connector_name: str,
    operation: str,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    retry_delay_seconds: float = DEFAULT_RETRY_DELAY_SECONDS,
) -> T:
    """Calls `fn()` (a zero-arg async callable wrapping one connector
    call) up to `max_attempts` times, via tenacity.

    Returns the first successful result. Every failed attempt is logged
    (structlog, so a bound `correlation_id` rides along). When every
    attempt fails, raises `ConnectorError` carrying `connector_name`,
    `operation`, the attempt count and the last attempt's real error.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")

    def log_failure(state: RetryCallState) -> None:
        error = state.outcome.exception() if state.outcome is not None else None
        _logger.warning(
            "connector_call_failed",
            connector=connector_name,
            operation=operation,
            attempt=state.attempt_number,
            max_attempts=max_attempts,
            error=describe_exception(error) if error is not None else "",
        )

    retrying = AsyncRetrying(
        stop=stop_after_attempt(max_attempts),
        wait=wait_fixed(retry_delay_seconds),
        after=log_failure,
        reraise=False,
    )
    try:
        return await retrying(fn)
    except RetryError as exhausted:
        last_error = exhausted.last_attempt.exception()
        raise ConnectorError(
            f"connector '{connector_name}' operation '{operation}' failed after "
            f"{max_attempts} attempt(s)",
            connector_name=connector_name,
            operation=operation,
            attempts=max_attempts,
            detail=str(last_error),
        ) from last_error
