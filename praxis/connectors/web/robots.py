# praxis/connectors/web/robots.py
"""robots.txt enforcement, cached per origin (spec §6.1).

Parsing uses **Protego**, the robots.txt parser Scrapy ships. The stdlib
`urllib.robotparser` it replaces ignores the `*` and `$` wildcards most
real sites use (`Disallow: /*?session=`), so it allowed URLs the site had
asked crawlers to skip. Protego implements Google's matching rules,
including wildcards and longest-match precedence between Allow/Disallow.

robots.txt itself is fetched through `guarded_fetch` (the same SSRF-safe
path as the page it gates). Any failure fetching it is treated like a
missing file: allow by default (spec: "404 (allow-by-default)").

The file text is cached per origin (`scheme://host[:port]`) for 900s,
process-wide, because robots rules are per site, not per task.
"""

from __future__ import annotations

from urllib.parse import urlsplit

import httpx
from protego import Protego

from praxis.cache.memory_cache import InMemoryCache
from praxis.connectors.web import guarded_fetch
from praxis.connectors.web.errors import FETCH_ERRORS

DEFAULT_USER_AGENT = "PraxisBot"
ROBOTS_CACHE_TTL_SECONDS = 900
_ROBOTS_MAX_BYTES = 200_000

_robots_cache = InMemoryCache()


async def _fetch_robots_text(origin: str) -> str:
    try:
        result = await guarded_fetch.fetch(
            f"{origin}/robots.txt",
            max_bytes=_ROBOTS_MAX_BYTES,
            allowed_content_types=("text/plain", "text/html"),
        )
    except (*FETCH_ERRORS, httpx.HTTPError):
        return ""
    if result.status_code >= 400:
        return ""
    return result.content.decode("utf-8", errors="replace")


async def _rules_for(url: str) -> Protego:
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    robots_text = await _robots_cache.get(origin)
    if robots_text is None:
        robots_text = await _fetch_robots_text(origin)
        await _robots_cache.set(origin, robots_text, ttl_seconds=ROBOTS_CACHE_TTL_SECONDS)
    return Protego.parse(robots_text)


async def is_allowed(url: str, user_agent: str = DEFAULT_USER_AGENT) -> bool:
    """True if `user_agent` may fetch `url` per its origin's robots.txt."""
    return (await _rules_for(url)).can_fetch(url, user_agent)


async def crawl_delay(url: str, user_agent: str = DEFAULT_USER_AGENT) -> float | None:
    """The origin's `Crawl-delay` for `user_agent`, in seconds, if it set one."""
    return (await _rules_for(url)).crawl_delay(user_agent)
