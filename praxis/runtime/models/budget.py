"""Cost guard: a hard token cap that survives restarts and shared processes."""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator
from pathlib import Path

from praxis.runtime.kernel.errors import RuntimeFault
from praxis.runtime.models.base import Completed, ModelClient, ModelEvent, ModelRequest

_LOCK = threading.Lock()


class BudgetExceeded(RuntimeFault):
    """The configured token budget is spent; no further model calls are made."""


class Ledger:
    """Running token total, in memory or in a JSON file shared across processes."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path else None
        self._memory = 0

    def spent(self) -> int:
        if self._path is None:
            return self._memory
        try:
            return int(json.loads(self._path.read_text(encoding="utf-8"))["tokens"])
        except (FileNotFoundError, ValueError, KeyError):
            return 0

    def add(self, tokens: int) -> int:
        with _LOCK:
            total = self.spent() + tokens
            if self._path is None:
                self._memory = total
            else:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._path.write_text(json.dumps({"tokens": total}), encoding="utf-8")
            return total


class BudgetedModel(ModelClient):
    def __init__(self, inner: ModelClient, budget_tokens: int, ledger: Ledger) -> None:
        self._inner = inner
        self._budget = budget_tokens
        self.ledger = ledger
        self.name = inner.name

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        spent = self.ledger.spent()
        if spent >= self._budget:
            raise BudgetExceeded(
                f"token budget spent ({spent}/{self._budget}); refusing to call the model"
            )
        async for event in self._inner.stream(request):
            if isinstance(event, Completed):
                self.ledger.add(event.usage.input_tokens + event.usage.output_tokens)
            yield event


class DollarBudget(ModelClient):
    """Refuses to call the model once the estimated spend reaches the dollar budget."""

    def __init__(
        self,
        inner: ModelClient,
        limit_usd: float,
        price_in: float,
        price_out: float,
        ledger: Ledger,
    ) -> None:
        self._inner = inner
        self._limit = limit_usd
        self._in = price_in
        self._out = price_out
        self.ledger = ledger  # counts micro-dollars, so it shares the token Ledger format
        self.name = inner.name

    def spent_usd(self) -> float:
        return self.ledger.spent() / 1_000_000

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        spent = self.spent_usd()
        if spent >= self._limit:
            raise BudgetExceeded(
                f"dollar budget spent (${spent:.4f} of ${self._limit:.2f}); refusing to call "
                "the model"
            )
        async for event in self._inner.stream(request):
            if isinstance(event, Completed):
                cost = (
                    event.usage.input_tokens * self._in + event.usage.output_tokens * self._out
                ) / 1_000_000
                self.ledger.add(round(cost * 1_000_000))
            yield event
