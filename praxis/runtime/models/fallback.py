"""Falls back to the next model when the main one is unavailable."""

from __future__ import annotations

from collections.abc import AsyncIterator

from praxis.runtime.config.schema import ModelSection
from praxis.runtime.models.base import ModelClient, ModelEvent, ModelRequest

# Failures that mean "this model cannot serve now", not "the request is wrong".
_UNAVAILABLE = (
    "overloaded",
    "not_found",
    "notfound",
    "model_not_found",
    "does not exist",
    "unavailable",
    "deprecated",
    "retired",
    "529",
    "503",
)


def unavailable(exc: BaseException) -> bool:
    status = getattr(exc, "status_code", None)
    if status in (404, 503, 529):
        return True
    text = f"{type(exc).__name__} {exc}".lower()
    return any(hint in text for hint in _UNAVAILABLE)


class FallbackModel(ModelClient):
    def __init__(self, primary: ModelClient, config: ModelSection) -> None:
        self._primary = primary
        self._config = config
        self.name = primary.name
        self.active = config.name
        self._clients: dict[str, ModelClient] = {config.name: primary}

    def _client(self, name: str) -> ModelClient:
        if name not in self._clients:
            from praxis.runtime.models.factory import PROVIDERS

            cfg = self._config.model_copy(update={"name": name, "fallback_models": []})
            self._clients[name] = PROVIDERS.get(cfg.provider)(cfg)
        return self._clients[name]

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        names = [self.active, *[n for n in self._config.fallback_models if n != self.active]]
        last: BaseException | None = None
        for name in names:
            streamed = False
            try:
                async for event in self._client(name).stream(request):
                    streamed = True
                    yield event
                self.active = name
                self.name = name
                return
            except Exception as exc:  # noqa: BLE001 - decide below whether to fall back
                if streamed or not unavailable(exc):
                    raise
                last = exc
        assert last is not None
        raise last
