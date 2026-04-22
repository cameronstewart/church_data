"""Discover and expand sitemap.xml URLs for church and directory sites.

Sitemaps are a high-signal source because many sites expose their
sermon pages, parish listings, or article archives only via sitemap
without a corresponding HTML nav link. The helpers in this module:

  1. find candidate sitemap URLs (``robots.txt`` Sitemap: directive,
     plus common well-known paths),
  2. fetch a sitemap (handling gzip + sitemap indexes), returning a
     flat list of URLs bounded by max_urls / max_depth,
  3. filter the URL list against sermon/parish path patterns.

Defensive parsing: malformed XML returns ``[]`` rather than raising
so a broken sitemap never takes down a crawl run.
"""

from __future__ import annotations

import gzip
import logging
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse

import httpx

from .. import config

logger = logging.getLogger(__name__)

_WELL_KNOWN_SITEMAP_PATHS: tuple[str, ...] = (
    "/sitemap.xml",
    "/sitemap_index.xml",
    "/wp-sitemap.xml",
    "/sitemap.xml.gz",
)

_SITEMAP_NS: dict[str, str] = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}

# Path-substring patterns that flag a sitemap URL as a likely sermon or
# parish page. Matched case-insensitively against the URL path.
SERMON_PATH_PATTERNS: tuple[str, ...] = (
    "sermon",
    "sermons",
    "podcast",
    "messages",
    "message",
    "teaching",
    "watch",
    "media",
    "listen",
    "series",
)

PARISH_PATH_PATTERNS: tuple[str, ...] = (
    "parish",
    "parishes",
    "church",
    "churches",
    "congregation",
    "find-a-church",
    "directory",
    "livestream",
    "livestreams",
)


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


@lru_cache(maxsize=256)
def _fetch_text_cached(url: str, user_agent: str, timeout: float) -> Optional[str]:
    """Cached plain-text fetch. One call per (url, UA, timeout) per process."""
    try:
        resp = httpx.get(
            url,
            headers={"User-Agent": user_agent},
            timeout=timeout,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        logger.debug("sitemap fetch failed %s: %s", url, exc)
        return None
    if resp.status_code >= 400:
        return None
    return resp.text


def _fetch_robots(base_url: str, client: Optional[httpx.Client] = None) -> Optional[str]:
    """Fetch and return robots.txt body for a site. ``None`` if unreachable.

    Memoised per (origin, UA) so a sitemap+robots pipeline only incurs
    one HTTP call per host.
    """
    origin = _origin(base_url)
    robots_url = f"{origin}/robots.txt"
    if client is not None:
        try:
            resp = client.get(robots_url, follow_redirects=True)
        except httpx.HTTPError as exc:
            logger.debug("robots fetch failed %s: %s", robots_url, exc)
            return None
        if resp.status_code >= 400:
            return None
        return resp.text
    return _fetch_text_cached(robots_url, config.USER_AGENT, config.HTTP_TIMEOUT)


def _sitemap_urls_from_robots(robots_body: str) -> list[str]:
    """Extract the URL from every ``Sitemap:`` directive in robots.txt."""
    urls: list[str] = []
    for line in robots_body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        if key.strip().lower() == "sitemap":
            value = value.strip()
            if value:
                urls.append(value)
    return urls


def discover_sitemaps(
    base_url: str, *, client: Optional[httpx.Client] = None
) -> list[str]:
    """Return candidate sitemap URLs for a site.

    Order of preference:
      1. Sitemap: directives from robots.txt (authoritative).
      2. Well-known paths (/sitemap.xml, /sitemap_index.xml, ...) — returned
         without probing to keep this function cheap; callers should attempt
         them in order and rely on fetch failure as signal.

    Deduplicates while preserving order.
    """
    origin = _origin(base_url)
    found: list[str] = []

    robots = _fetch_robots(base_url, client=client)
    if robots:
        for url in _sitemap_urls_from_robots(robots):
            found.append(url)

    for path in _WELL_KNOWN_SITEMAP_PATHS:
        found.append(origin + path)

    seen: set[str] = set()
    unique: list[str] = []
    for u in found:
        if u not in seen:
            seen.add(u)
            unique.append(u)
    return unique


def _decode_sitemap_body(
    body: bytes, content_encoding: str, url: str
) -> Optional[str]:
    """Return the XML text of a sitemap, handling gzip transport + .gz suffix."""
    # Explicit .gz suffix — the bytes are gzip-encoded regardless of header.
    if url.lower().endswith(".gz"):
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            logger.debug("sitemap gzip decode failed %s: %s", url, exc)
            return None
    elif content_encoding and "gzip" in content_encoding.lower():
        # httpx usually transparently decodes transport gzip, but handle
        # the case where it doesn't.
        try:
            body = gzip.decompress(body)
        except OSError:
            pass  # body was already decoded by httpx
    try:
        return body.decode("utf-8", errors="replace")
    except Exception as exc:
        logger.debug("sitemap decode failed %s: %s", url, exc)
        return None


def _parse_sitemap_xml(xml_text: str) -> tuple[list[str], list[str]]:
    """Parse sitemap XML.

    Returns ``(child_sitemap_urls, page_urls)`` — exactly one of the two
    lists will be non-empty for a well-formed sitemap (index vs urlset).
    Malformed XML returns two empty lists.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.debug("sitemap parse failed: %s", exc)
        return [], []

    # Root tag tells us which flavour we have. Ignore namespace for tag
    # name comparison so we also handle non-namespaced sitemaps.
    tag = root.tag.rsplit("}", 1)[-1].lower()
    children: list[str] = []
    pages: list[str] = []

    if tag == "sitemapindex":
        for loc in root.iter():
            loc_tag = loc.tag.rsplit("}", 1)[-1].lower()
            if loc_tag == "loc" and loc.text:
                children.append(loc.text.strip())
    elif tag == "urlset":
        for loc in root.iter():
            loc_tag = loc.tag.rsplit("}", 1)[-1].lower()
            if loc_tag == "loc" and loc.text:
                pages.append(loc.text.strip())
    return children, pages


def fetch_sitemap_urls(
    sitemap_url: str,
    *,
    client: Optional[httpx.Client] = None,
    max_urls: int = 5000,
    max_depth: int = 3,
) -> list[str]:
    """Fetch a sitemap (or sitemap index) and return a flat list of URLs.

    Recurses into sitemap-index children up to ``max_depth`` levels.
    Caps the returned list at ``max_urls`` (first-N, not sampled) to
    bound memory for huge sitemaps. Returns ``[]`` on any fetch or parse
    error — sitemap problems should never raise.
    """
    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    )
    results: list[str] = []
    seen: set[str] = set()
    queue: list[tuple[str, int]] = [(sitemap_url, 0)]

    try:
        while queue and len(results) < max_urls:
            current, depth = queue.pop(0)
            if current in seen:
                continue
            seen.add(current)
            if depth > max_depth:
                continue

            try:
                resp = client.get(current, follow_redirects=True)
            except httpx.HTTPError as exc:
                logger.debug("sitemap fetch failed %s: %s", current, exc)
                continue
            if resp.status_code >= 400:
                continue

            xml_text = _decode_sitemap_body(
                resp.content,
                resp.headers.get("content-encoding", ""),
                current,
            )
            if not xml_text:
                continue

            children, pages = _parse_sitemap_xml(xml_text)
            for u in pages:
                if len(results) >= max_urls:
                    break
                results.append(u)
            for child in children:
                queue.append((child, depth + 1))
    finally:
        if owns_client:
            client.close()

    return results


def urls_matching(urls: Iterable[str], patterns: Iterable[str]) -> list[str]:
    """Filter URLs whose path contains any of the given substrings.

    Matching is case-insensitive on the path portion only (host is not
    checked, callers do their own host filtering).
    """
    lowered = [p.lower() for p in patterns]
    out: list[str] = []
    seen: set[str] = set()
    for url in urls:
        if url in seen:
            continue
        seen.add(url)
        try:
            path = urlparse(url).path.lower()
        except Exception:
            continue
        if any(pat in path for pat in lowered):
            out.append(url)
    return out
