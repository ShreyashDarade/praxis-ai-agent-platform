# praxis/connectors/web/crawler.py
"""Bounded same-host crawl, driven by Crawlee.

Crawlee's `BasicCrawler` owns the crawl mechanics: the request queue and
URL de-duplication, depth tracking (`max_crawl_depth`), the page budget
(`max_requests_per_crawl`) and the autoscaled concurrency pool. Praxis
keeps ownership of everything that touches the network, so the crawl is
exactly as safe as a single `read_page`:

- every request is made by `guarded_fetch` inside the request handler
  (SSRF-validated, IP-pinned, redirect/size/content-type bounded).
  Crawlee's own HTTP client and its robots.txt fetcher are never used,
  because they would bypass that guard;
- robots.txt is checked per page by `praxis.connectors.web.robots`;
- links come from `extract.extract_links` (courlan), restricted to the
  seed's exact host.

Each crawl gets its own in-memory storage and request queue, dropped at
the end, so concurrent crawls (two tasks) never share a frontier and
nothing is written to disk. The wall clock is enforced twice: the handler
stops the crawler once the deadline passes, and an outer timeout ends the
run if a handler is still in flight; pages collected by then are kept.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from crawlee import ConcurrencySettings
from crawlee.crawlers import BasicCrawler, BasicCrawlingContext
from crawlee.storage_clients import MemoryStorageClient
from crawlee.storages import RequestQueue

from praxis.connectors.web import guarded_fetch, robots
from praxis.connectors.web.errors import FETCH_ERRORS
from praxis.connectors.web.extract import extract_links, extract_text

_CRAWLEE_LOGGER = logging.getLogger("praxis.connectors.web.crawlee")
_CRAWLEE_LOGGER.setLevel(logging.WARNING)


@dataclass(frozen=True)
class CrawlLimits:
    max_pages: int = 5
    max_depth: int = 2
    max_concurrency: int = 2
    wall_clock_seconds: float = 25.0
    max_total_bytes: int = 6_000_000

    def __post_init__(self) -> None:
        if self.max_pages < 1 or self.max_depth < 0 or self.max_concurrency < 1:
            raise ValueError("max_pages and max_concurrency must be >= 1, max_depth >= 0")
        if self.wall_clock_seconds <= 0 or self.max_total_bytes < 1:
            raise ValueError("wall_clock_seconds and max_total_bytes must be positive")


@dataclass
class CrawlResult:
    pages: list[tuple[str, str]] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    total_bytes: int = 0
    timed_out: bool = False


async def crawl_site(
    start_url: str, limits: CrawlLimits, *, user_agent: str = robots.DEFAULT_USER_AGENT
) -> CrawlResult:
    """Fetches up to `limits.max_pages` same-host pages reachable from `start_url`."""
    result = CrawlResult()
    deadline = time.monotonic() + limits.wall_clock_seconds
    budget_lock = asyncio.Lock()
    started = 0

    storage = MemoryStorageClient()
    queue = await RequestQueue.open(alias=f"crawl-{uuid.uuid4().hex}", storage_client=storage)
    crawler = BasicCrawler(
        request_manager=queue,
        storage_client=storage,
        max_requests_per_crawl=limits.max_pages,
        max_crawl_depth=limits.max_depth,
        # A page that fails is a page that yields nothing; re-fetching it
        # would spend the wall clock the rest of the crawl needs.
        max_request_retries=0,
        use_session_pool=False,
        retry_on_blocked=False,
        configure_logging=False,
        concurrency_settings=ConcurrencySettings(
            min_concurrency=1,
            max_concurrency=limits.max_concurrency,
            desired_concurrency=limits.max_concurrency,
        ),
        request_handler_timeout=timedelta(seconds=limits.wall_clock_seconds),
        _logger=_CRAWLEE_LOGGER,
    )

    @crawler.router.default_handler
    async def handle(context: BasicCrawlingContext) -> None:
        nonlocal started
        url = context.request.url
        # Crawlee's max_requests_per_crawl is checked as requests finish,
        # so concurrent handlers can overshoot it; this is the hard cap.
        async with budget_lock:
            if started >= limits.max_pages:
                crawler.stop("page budget reached")
                return
            started += 1
        if time.monotonic() >= deadline:
            result.timed_out = True
            crawler.stop("wall clock exhausted")
            return
        try:
            if not await robots.is_allowed(url, user_agent=user_agent):
                result.skipped[url] = "robots_disallowed"
                return
            fetched = await guarded_fetch.fetch(url)
        except FETCH_ERRORS as exc:
            result.skipped[url] = type(exc).__name__
            return
        except Exception as exc:  # noqa: BLE001 - one bad page never aborts the crawl
            result.skipped[url] = type(exc).__name__
            return

        async with budget_lock:
            if result.total_bytes + len(fetched.content) > limits.max_total_bytes:
                result.skipped[url] = "byte_budget_exhausted"
                return
            result.total_bytes += len(fetched.content)

        text = await asyncio.to_thread(extract_text, fetched.content, fetched.content_type, url=url)
        result.pages.append((url, text))
        if context.request.crawl_depth < limits.max_depth:
            links = await asyncio.to_thread(
                extract_links, fetched.content, fetched.content_type, url
            )
            if links:
                await context.add_requests(links)

    try:
        await asyncio.wait_for(crawler.run([start_url]), timeout=limits.wall_clock_seconds + 2)
    except TimeoutError:
        result.timed_out = True
    finally:
        await queue.drop()
    return result
