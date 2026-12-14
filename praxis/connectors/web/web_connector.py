# praxis/connectors/web/web_connector.py
"""`WebConnector`: web search/read/crawl behind the same `Connector`
interface as every other external system Praxis talks to (spec §6.1's
closing line: "no special-cased subsystem, just a connector whose
`read()` implementation happens to carry these extra guarantees because
of what it reads from - the open web, not a system you configured").

This is the most safety-dense connector in the codebase - every method
that touches an external URL goes through the full pipeline this
subpackage builds up, module by module:

- `ssrf.py` - DNS-resolve + validate + reject credentials, before any
  connection, on every hop.
- `guarded_fetch.py` - SSRF-safe pinned fetch, manual bounded redirects,
  content-type + byte-cap enforcement, streamed.
- `robots.py` - per-origin robots.txt (Protego), cached.
- `extract.py` - fetched bytes -> main-content text (trafilatura) and
  normalised same-host links (courlan).
- `crawler.py` - multi-page crawl mechanics (Crawlee).
- `untrusted.py` - plain text -> explicitly tagged untrusted content,
  applied to every distilled result this connector ever returns.
- The distillation pass itself (spec §5's "distill before it reaches
  the context window") - a cheap-tier (`"routing"` purpose) LLM call
  through the same `LLMCatalogue`/`PromptManager` every other
  LLM-calling component in this codebase uses (Phase 4/6/7's own
  pattern, e.g. `praxis.ingestion.enrichment.document_enrichment`).

**The one rule this whole phase exists to enforce** (spec §6.1's
"prior-context-only fetch", spec §20's "exfiltration via a synthesized
fetch is closed structurally, not by review"): `read_page`/`crawl`
refuse outright - `PriorContextViolationError`, before any network
activity at all - to fetch a URL that isn't already in the caller-
supplied `known_urls` set. `known_urls` is never supplied by an LLM's
own freshly-generated output; it is populated exclusively by
`praxis.orchestration.orchestrator.Orchestrator` from the task's validated
intent text and prior tool results (regex-extracted, see that module),
and passed into every skill call as a plain kwarg - a synthesized or
prompt-injected tool cannot manufacture membership in this set merely
by generating a URL string, because this check runs here, in the
connector, regardless of what any generated code contains.
"""

from __future__ import annotations

import asyncio
from typing import Any

from praxis.connectors.factory import ConnectorFactory, register_connector_factory
from praxis.connectors.web import guarded_fetch, robots, untrusted
from praxis.connectors.web.crawler import CrawlLimits, crawl_site
from praxis.connectors.web.errors import (
    PriorContextViolationError,
    RobotsDisallowedError,
    SearchProviderNotConfiguredError,
)
from praxis.connectors.web.extract import extract_text
from praxis.connectors.web.search_provider import SearchProvider, build_search_provider
from praxis.core.interfaces import Connector, ConnectorDescription, HealthStatus
from praxis.llm.catalogue import LLMCatalogue
from praxis.llm.prompt_manager import PromptManager

_DISTILL_PROMPT_NAME = "distill_page"
_DISTILL_PROMPT_VERSION = "v1"
_DEFAULT_USER_AGENT = "PraxisBot"


class WebConnector(Connector):
    read_only = True

    def __init__(
        self,
        *,
        search_provider: SearchProvider | None = None,
        catalogue: LLMCatalogue | None = None,
        prompt_manager: PromptManager | None = None,
        name: str = "web",
        user_agent: str = _DEFAULT_USER_AGENT,
    ) -> None:
        self.name = name
        self._search_provider = search_provider
        self._catalogue = catalogue if catalogue is not None else LLMCatalogue()
        self._prompt_manager = prompt_manager if prompt_manager is not None else PromptManager()
        self._user_agent = user_agent

    async def describe(self) -> ConnectorDescription:
        return ConnectorDescription(
            kind="web",
            schema={
                "capabilities": ["search", "read", "crawl"],
                "search_configured": self._search_provider is not None,
            },
        )

    async def read(self, query: str, **params: Any) -> Any:
        """Generic `Connector.read()` conformance (spec §6): dispatches
        on `params["mode"]` ("search"|"read"|"crawl"). The three named
        async methods below (`search`/`read_page`/`crawl`) are what
        every real caller in this codebase actually uses directly (the
        three skills in `praxis.skills`); this exists only so
        `WebConnector` satisfies the same generic contract every other
        connector in the registry does.
        """
        mode = params.get("mode", "search")
        if mode == "search":
            queries = params.get("queries") or [query]
            return await self.search(
                objective=params.get("objective", query),
                queries=queries,
                max_results=params.get("max_results", 5),
            )
        if mode == "read":
            return await self.read_page(
                query,
                question=params.get("question", query),
                known_urls=params.get("known_urls") or set(),
            )
        if mode == "crawl":
            return await self.crawl(
                query,
                question=params.get("question", query),
                known_urls=params.get("known_urls") or set(),
            )
        raise ValueError(f"WebConnector.read: unknown mode '{mode}' (expected search/read/crawl)")

    async def health(self) -> HealthStatus:
        # "The web" has no single health endpoint to poll (unlike every
        # other connector in this registry) - never raises; reports
        # whether a search provider is configured as the one cheap,
        # meaningful signal available, matching every other connector's
        # "health() never raises" discipline.
        detail = "" if self._search_provider is not None else "no search provider configured"
        return HealthStatus(name=self.name, healthy=True, detail=detail)

    # ------------------------------------------------------------------ #
    # search
    # ------------------------------------------------------------------ #

    async def search(
        self, objective: str, queries: list[str], max_results: int = 5, *, news: bool = False
    ) -> list[dict]:
        """Runs every query in `queries` against the configured search
        provider, deduping results by URL across queries. `objective`
        is accepted (per this phase's declared signature) for future
        provider implementations that can use it to steer relevance,
        even though `TavilySearchProvider` itself doesn't use it today.

        Raises `SearchProviderNotConfiguredError` - never a silent empty
        list disguised as "no results found" - when no provider is
        configured (spec §7: web access is an explicit deployment-level
        toggle, off by default).
        """
        if self._search_provider is None:
            raise SearchProviderNotConfiguredError(
                "web_search requires a configured search provider (e.g. PRAXIS_TAVILY_API_KEY "
                "set so a TavilySearchProvider can be constructed); refusing to return an empty "
                "result set disguised as a real search"
            )

        seen_urls: set[str] = set()
        results: list[dict] = []
        for query in queries:
            items = await self._search_provider.search(query, max_results=max_results, news=news)
            for item in items:
                if item.url in seen_urls:
                    continue
                seen_urls.add(item.url)
                results.append({"title": item.title, "url": item.url, "content": item.content})
        return results

    # ------------------------------------------------------------------ #
    # read_page
    # ------------------------------------------------------------------ #

    async def read_page(self, url: str, question: str, known_urls: set[str]) -> str:
        """Guarded-fetch -> robots check -> extract -> distill -> wrap.

        Raises `PriorContextViolationError` if `url` is not already in
        `known_urls` (see this module's docstring - checked first, before
        any network activity), `RobotsDisallowedError` if the origin's
        robots.txt disallows it, or any `guarded_fetch` error
        (`ssrf.SSRFRejectedError`, `TooManyRedirectsError`,
        `DisallowedContentTypeError`, `ByteCapExceededError`) - every one
        a distinguishable typed failure, never a fabricated success.
        """
        if url not in known_urls:
            raise PriorContextViolationError(
                f"refusing to fetch '{url}': it does not appear in the task's validated prior "
                "context (the intent text or an earlier tool result) - only URLs already "
                "established by prior context may be fetched (spec §6.1 prior-context-only fetch)",
                url=url,
            )

        if not await robots.is_allowed(url, user_agent=self._user_agent):
            raise RobotsDisallowedError(
                f"robots.txt disallows fetching '{url}' for user agent '{self._user_agent}'",
                url=url,
                user_agent=self._user_agent,
            )

        fetch_result = await guarded_fetch.fetch(url)
        text = await asyncio.to_thread(
            extract_text, fetch_result.content, fetch_result.content_type, url=url
        )

        distilled = await self._distill(text, question=question, source=url)
        return untrusted.wrap_untrusted(distilled, source=url)

    # ------------------------------------------------------------------ #
    # crawl
    # ------------------------------------------------------------------ #

    async def crawl(
        self,
        start_url: str,
        question: str,
        known_urls: set[str],
        *,
        max_pages: int = 5,
        max_depth: int = 2,
        max_concurrency: int = 2,
        wall_clock_seconds: float = 25.0,
        max_total_bytes: int = 6_000_000,
    ) -> str:
        """Bounded same-host crawl from `start_url` (Crawlee-driven, see
        `praxis.connectors.web.crawler`), distilled once over the combined
        text. Degrades to whatever was collected if the wall clock runs out.

        Only `start_url` is checked against `known_urls`: spec §6.1 scopes
        the prior-context rule to the seed; links found mid-crawl need not
        be known in advance.
        """
        if start_url not in known_urls:
            raise PriorContextViolationError(
                f"refusing to crawl from '{start_url}': it does not appear in the task's "
                "validated prior context (spec §6.1 prior-context-only fetch)",
                url=start_url,
            )
        limits = CrawlLimits(
            max_pages=max_pages,
            max_depth=max_depth,
            max_concurrency=max_concurrency,
            wall_clock_seconds=wall_clock_seconds,
            max_total_bytes=max_total_bytes,
        )
        crawled = await crawl_site(start_url, limits, user_agent=self._user_agent)

        combined_text = "\n\n---\n\n".join(
            f"[Source: {page_url}]\n{page_text}" for page_url, page_text in crawled.pages
        )
        if not combined_text.strip():
            distilled = "(no content was successfully retrieved during the crawl)"
        else:
            source_label = f"crawl starting at {start_url} ({len(crawled.pages)} page(s) fetched)"
            distilled = await self._distill(combined_text, question=question, source=source_label)
        return untrusted.wrap_untrusted(distilled, source=f"crawl:{start_url}")

    # ------------------------------------------------------------------ #
    # shared distillation (spec §5: "distill before it reaches the
    # context window" - a cheap-tier LLM call, never the raw fetched
    # text handed to the orchestrating LLM)
    # ------------------------------------------------------------------ #

    async def _distill(self, text: str, *, question: str, source: str) -> str:
        prompt = self._prompt_manager.render(
            _DISTILL_PROMPT_NAME,
            _DISTILL_PROMPT_VERSION,
            text=text,
            question=question,
            source=source,
        )
        return await self._catalogue.complete("routing", prompt)


register_connector_factory(
    ConnectorFactory(
        name="web",
        # With the web tools on, search always has an engine: Tavily when a
        # key is set, otherwise keyless DuckDuckGo (build_search_provider).
        is_configured=lambda settings: settings.web_tools_enabled or bool(settings.tavily_api_key),
        build=lambda settings: WebConnector(search_provider=build_search_provider(settings)),
    )
)
