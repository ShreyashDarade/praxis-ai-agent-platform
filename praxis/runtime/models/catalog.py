"""Which models a provider key can use: checks the key and lists the provider's models.

Used by the Settings page so a key is checked when it is saved, and the model menus
offer only models the key can reach. Asks the provider's own model list endpoint, which
costs nothing.
"""

from __future__ import annotations

import time
from typing import Any

OPENAI_URL = "https://api.openai.com/v1"
ANTHROPIC_URL = "https://api.anthropic.com/v1"
CACHE_SECONDS = 600

# Models that chat; the rest of an OpenAI list (embeddings, speech, images...) cannot.
_OPENAI_CHAT = ("gpt-", "o1", "o3", "o4", "o5", "chatgpt-")
_OPENAI_NOT_CHAT = (
    "embedding", "tts", "whisper", "dall-e", "audio", "realtime", "transcribe",
    "image", "moderation", "search", "instruct", "codex",
)  # fmt: skip

_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}


class KeyRejected(Exception):
    """The provider said no: a wrong, revoked or unauthorised key."""


class ProviderUnreachable(Exception):
    """No answer from the provider (offline, proxy, timeout)."""


def _client(http: Any):
    import httpx

    return http or httpx.AsyncClient(timeout=20)


async def list_models(provider: str, key: str, *, base_url: str | None = None, http: Any = None,
                      fresh: bool = False) -> list[dict[str, Any]]:  # fmt: skip
    """[{id, name}] the key may use, newest first. Raises KeyRejected / ProviderUnreachable."""
    import httpx

    cache_key = (provider, key[-12:] + (base_url or ""))
    cached = _cache.get(cache_key)
    if cached and not fresh and time.time() - cached[0] < CACHE_SECONDS:
        return cached[1]
    if provider == "openai":
        url, headers = (
            f"{(base_url or OPENAI_URL).rstrip('/')}/models",
            {"Authorization": f"Bearer {key}"},
        )
    elif provider == "anthropic":
        url = f"{(base_url or ANTHROPIC_URL).rstrip('/')}/models?limit=100"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    else:
        raise ValueError(f"no model list for provider {provider!r}")
    try:
        async with _client(http) as client:
            r = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise ProviderUnreachable(f"could not reach {provider}: {exc}") from exc
    if r.status_code in (401, 403):
        raise KeyRejected(f"{provider} did not accept this key ({r.status_code}): {_reason(r)}")
    if r.status_code >= 400:
        raise ProviderUnreachable(f"{provider} answered {r.status_code}: {_reason(r)}")
    data = r.json().get("data", [])
    if provider == "openai":
        rows = [
            {"id": m["id"], "name": m["id"], "created": m.get("created", 0)}
            for m in data
            if m.get("id", "").startswith(_OPENAI_CHAT)
            and not any(word in m["id"] for word in _OPENAI_NOT_CHAT)
        ]
        rows.sort(key=lambda m: (-int(m["created"] or 0), m["id"]))
    else:
        rows = [
            {
                "id": m["id"],
                "name": m.get("display_name") or m["id"],
                "created": m.get("created_at", ""),
            }
            for m in data
            if m.get("id")
        ]
        rows.sort(key=lambda m: str(m["created"]), reverse=True)
    models = [{"id": m["id"], "name": m["name"]} for m in rows]
    _cache[cache_key] = (time.time(), models)
    return models


def recommended(provider: str, models: list[dict[str, Any]]) -> str | None:
    """A sensible default from a key's list: the newest general model, not a niche variant."""
    import re

    ids = [m["id"] for m in models]
    if not ids:
        return None
    if provider == "openai":
        general = [i for i in ids if re.fullmatch(r"gpt-\d+(\.\d+)?(-[a-z]+)?", i)]
        return general[0] if general else ids[0]
    if provider == "anthropic":
        sonnet = [i for i in ids if "sonnet" in i]
        return sonnet[0] if sonnet else ids[0]
    return ids[0]


def _reason(response: Any) -> str:
    try:
        body = response.json()
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("type") or "")[:200]
        return str(err or body)[:200]
    except ValueError:
        return response.text[:200]
