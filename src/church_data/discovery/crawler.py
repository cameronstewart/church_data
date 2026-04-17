"""Given a church website, find candidate RSS/podcast feed URLs."""

from __future__ import annotations

import logging
import time
from typing import Iterable, List, Optional
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from .. import config

logger = logging.getLogger(__name__)

_CANDIDATE_PATHS = ("", "/", "/podcast", "/podcasts", "/sermons", "/media", "/listen", "/feed")


def _robot_allows(url: str, user_agent: str) -> bool:
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    rp = RobotFileParser()
    rp.set_url(robots_url)
    try:
        rp.read()
    except Exception:
        return True  # fail-open for Phase 1
    try:
        return rp.can_fetch(user_agent, url)
    except Exception:
        return True


def _fetch(url: str, client: httpx.Client) -> Optional[str]:
    try:
        response = client.get(url, follow_redirects=True)
    except httpx.HTTPError as exc:
        logger.debug("fetch failed %s: %s", url, exc)
        return None
    if response.status_code >= 400:
        return None
    ctype = response.headers.get("content-type", "")
    if "html" not in ctype and "xml" not in ctype:
        return None
    return response.text


def _extract_feed_urls(html: str, base_url: str) -> List[str]:
    soup = BeautifulSoup(html, "lxml")
    found: List[str] = []

    for link in soup.find_all("link", rel=lambda v: v and "alternate" in v):
        ctype = (link.get("type") or "").lower()
        href = link.get("href")
        if href and ("rss" in ctype or "atom" in ctype or "xml" in ctype):
            found.append(urljoin(base_url, href))

    for a in soup.find_all("a", href=True):
        href = a["href"]
        lower = href.lower()
        if any(host in lower for host in config.PODCAST_HOST_PATTERNS):
            found.append(urljoin(base_url, href))
            continue
        if any(hint in lower for hint in config.FEED_PATH_HINTS):
            found.append(urljoin(base_url, href))

    # Deduplicate while preserving order.
    seen: set[str] = set()
    unique: List[str] = []
    for url in found:
        if url in seen:
            continue
        seen.add(url)
        unique.append(url)
    return unique


def find_feeds_for_site(
    site_url: str, *, client: Optional[httpx.Client] = None
) -> List[str]:
    """Return candidate feed URLs discovered on a church website."""
    if not site_url:
        return []

    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    )
    candidates: List[str] = []
    try:
        if not _robot_allows(site_url, config.USER_AGENT):
            logger.info("robots.txt disallows %s", site_url)
            return []

        for suffix in _CANDIDATE_PATHS:
            url = urljoin(site_url.rstrip("/") + "/", suffix.lstrip("/")) if suffix else site_url
            html = _fetch(url, client)
            if not html:
                continue
            candidates.extend(_extract_feed_urls(html, url))
            time.sleep(config.PER_HOST_DELAY_SECONDS)
    finally:
        if owns_client:
            client.close()

    # Final dedup.
    seen: set[str] = set()
    result: List[str] = []
    for url in candidates:
        if url in seen:
            continue
        seen.add(url)
        result.append(url)
    return result


def find_feeds_for_sites(sites: Iterable[str]) -> dict[str, List[str]]:
    out: dict[str, List[str]] = {}
    with httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    ) as client:
        for site in sites:
            out[site] = find_feeds_for_site(site, client=client)
    return out
