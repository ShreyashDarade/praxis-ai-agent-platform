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
import asyncio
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
    async def search(
        self, query: str, max_results: int = 5, *, news: bool = False
    ) -> list[SearchResultItem]:
        """`news=True` searches recent, dated news articles instead of the web."""


class DuckDuckGoSearchProvider(SearchProvider):
    """Keyless search through the `ddgs` library (DuckDuckGo and its partners).

    No account or key, so a deployment can turn the web tools on without a
    paid search API. `news=True` queries the news vertical, which returns
    dated articles; the plain web vertical is the default.
    """

    def __init__(
        self, *, region: str | None = None, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    ) -> None:
        self._region = region
        self._timeout_seconds = timeout_seconds

    async def search(
        self, query: str, max_results: int = 5, *, news: bool = False
    ) -> list[SearchResultItem]:
        def run() -> list[dict]:
            from ddgs import DDGS

            client = DDGS(timeout=int(self._timeout_seconds))
            method = client.news if news else client.text
            extra = {"region": self._region} if self._region else {}  # None: the library's default
            return method(query, max_results=max_results, **extra) or []

        try:
            rows = await asyncio.to_thread(run)
        except Exception as exc:  # noqa: BLE001 - every library failure becomes one typed error
            raise SearchProviderError(
                f"duckduckgo search failed: {type(exc).__name__}: {exc}"
            ) from exc
        items = []
        for row in rows:
            url = row.get("url") or row.get("href") or ""
            if not url.startswith(("http://", "https://")):
                continue  # some backends return relative redirect links; unusable as a source
            content = row.get("body") or row.get("excerpt") or ""
            if row.get("date"):
                content = (
                    f"[{row['date']}{' · ' + row['source'] if row.get('source') else ''}] {content}"
                )
            items.append(SearchResultItem(title=row.get("title", ""), url=url, content=content))
        return items


def build_search_provider(settings) -> SearchProvider:
    """The provider `settings.web_search_provider` asks for ("auto": Tavily
    when a key is configured, otherwise keyless DuckDuckGo)."""
    choice = settings.web_search_provider
    if choice == "tavily" or (choice == "auto" and settings.tavily_api_key):
        if not settings.tavily_api_key:
            raise SearchProviderError(
                "web_search_provider is 'tavily' but PRAXIS_TAVILY_API_KEY is not set"
            )
        return TavilySearchProvider(api_key=settings.tavily_api_key)
    return DuckDuckGoSearchProvider()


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

    async def search(
        self, query: str, max_results: int = 5, *, news: bool = False
    ) -> list[SearchResultItem]:
        try:
            data = await self._client.search(
                query,
                max_results=max_results,
                timeout=self._timeout_seconds,
                topic="news" if news else "general",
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
