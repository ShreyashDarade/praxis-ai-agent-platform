# praxis/connectors/web/search_provider.py
"""Pluggable web search backends. `WebConnector.search` depends only on
the `SearchProvider` ABC; another engine is one more small adapter.

`TavilySearchProvider` uses Tavily's official SDK (`tavily-python`)
rather than hand-built HTTP, so request shape, auth and error types are
owned by the vendor library. SDK errors are re-raised as
`SearchProviderError`, keeping the vendor's exception types out of the
callers.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass

from tavily import AsyncTavilyClient

DEFAULT_TIMEOUT_SECONDS = 15.0


@dataclass
class SearchResultItem:
    title: str
    url: str
    content: str


class SearchProviderError(RuntimeError):
    """The search backend refused or failed the query."""


class SearchProvider(abc.ABC):
    @abc.abstractmethod
    async def search(self, query: str, max_results: int = 5) -> list[SearchResultItem]: ...


class TavilySearchProvider(SearchProvider):
    def __init__(
        self,
        api_key: str,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        client: AsyncTavilyClient | None = None,
    ) -> None:
        self._client = client if client is not None else AsyncTavilyClient(api_key=api_key)
        self._timeout_seconds = timeout_seconds

    async def search(self, query: str, max_results: int = 5) -> list[SearchResultItem]:
        try:
            data = await self._client.search(
                query, max_results=max_results, timeout=self._timeout_seconds
            )
        except Exception as exc:  # noqa: BLE001 - every SDK failure becomes one typed error
            raise SearchProviderError(f"tavily search failed: {type(exc).__name__}: {exc}") from exc
        return [
            SearchResultItem(
                title=item.get("title", ""),
                url=item.get("url", ""),
                content=item.get("content", ""),
            )
            for item in data.get("results", [])
        ]
