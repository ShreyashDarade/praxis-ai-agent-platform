# praxis/connectors/web/extract.py
"""Fetched bytes -> text and links, using established scraping frameworks.

- **Main-content extraction: trafilatura.** A web page is mostly
  navigation, footers, cookie banners and sidebars. trafilatura isolates
  the article body (with tables, as markdown) so the distillation step
  sees content, not chrome. A page trafilatura cannot find a body in
  (a bare link list, a tiny stub) falls back to plain BeautifulSoup text,
  so extraction never returns less than the page holds.
- **Link discovery: courlan** (trafilatura's URL library). It resolves
  relative links, drops fragments, tracking parameters (`utm_*`) and
  non-web schemes, and normalises URLs so one page is not crawled twice
  under two spellings.
- **PDF:** the ingestion pipeline's pypdfium2 extractor.

Every function here is synchronous and CPU-only; callers run them off the
event loop with `asyncio.to_thread`.
"""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import urldefrag, urlsplit

import courlan
import trafilatura
from bs4 import BeautifulSoup
from trafilatura.settings import use_config
from trafilatura.utils import decode_file

from praxis.ingestion.parsers.document_parser import DocumentParser

_HTML_TYPES = ("text/html", "application/xhtml+xml")


@lru_cache(maxsize=1)
def _trafilatura_config():
    config = use_config()
    # trafilatura's default timeout uses SIGALRM, which only works on the
    # main thread of a POSIX process. Extraction runs in a worker thread
    # here, and the caller already bounds the work (byte cap, wall clock).
    config.set("DEFAULT", "EXTRACTION_TIMEOUT", "0")
    return config


def _base_type(content_type: str) -> str:
    return content_type.split(";")[0].strip().lower()


def extract_text(content: bytes, content_type: str, *, url: str | None = None) -> str:
    """Readable text of `content`, chosen by `content_type`.

    Raises `ValueError` for a type it does not understand; `guarded_fetch`
    already refuses those, so this is a backstop.
    """
    base_type = _base_type(content_type)
    if base_type == "application/pdf":
        return DocumentParser._extract_pdf(content)
    if base_type in _HTML_TYPES:
        return _extract_html_main_content(content, url=url)
    if base_type.startswith("text/"):
        return content.decode("utf-8", errors="replace")
    raise ValueError(f"extract_text cannot handle content type '{content_type}'")


def _extract_html_main_content(content: bytes, *, url: str | None) -> str:
    extracted = trafilatura.extract(
        content,
        url=url,
        output_format="markdown",
        include_tables=True,
        include_comments=False,
        favor_recall=True,
        config=_trafilatura_config(),
    )
    if extracted and extracted.strip():
        return extracted
    return BeautifulSoup(content, "html.parser").get_text(separator="\n", strip=True)


def extract_links(content: bytes, content_type: str, base_url: str) -> list[str]:
    """Same-host, normalised, de-duplicated http(s) links found in `content`.

    "Same host" is the exact `host:port` of `base_url`, not just the same
    registered domain, so a crawl never wanders onto a sibling subdomain.
    A page that is not HTML, or cannot be parsed, has no links.
    """
    if _base_type(content_type) not in _HTML_TYPES:
        return []
    try:
        html = decode_file(content)
        candidates = courlan.extract_links(
            html, url=base_url, external_bool=False, with_nav=True, strict=False
        )
    except Exception:  # noqa: BLE001 - a malformed page yields no links, never a crawl crash
        return []
    host = urlsplit(base_url).netloc
    links: list[str] = []
    for candidate in candidates:
        # normalize_url drops tracking parameters (utm_*) and sorts the
        # query; the fragment never names a different page.
        link = urldefrag(courlan.normalize_url(candidate)).url
        parsed = urlsplit(link)
        if parsed.scheme in ("http", "https") and parsed.netloc == host and link not in links:
            links.append(link)
    return links
