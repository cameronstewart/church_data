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
from . import sitemap as sitemap_mod, youtube as youtube_mod

logger = logging.getLogger(__name__)

_CANDIDATE_PATHS = (
    "", "/",
    # Original set.
    "/podcast", "/podcasts", "/sermons", "/media", "/listen", "/feed",
    # Extended set — common aliases observed during the bulk backfill
    # pass across ~10k church sites. Each adds one more HTML scan for
    # <link rel=alternate> + feed-path anchors, no extra feed-URL probing.
    "/teaching", "/teachings", "/messages", "/message", "/talks",
    "/resources", "/resource", "/downloads", "/archive", "/archives",
    "/weekly", "/weekly-messages", "/watch", "/audio", "/video",
    "/rss", "/rss.xml",
)

# Cap how many sitemap-discovered sermon/podcast pages we'll fetch per site.
# Picked empirically — a site with hundreds of sermon pages rarely reveals
# a new feed URL after the first few.
_SITEMAP_MAX_PAGES = 15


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


def _sitemap_page_candidates(
    site_url: str, client: httpx.Client
) -> List[str]:
    """Return likely sermon/podcast page URLs for a site from its sitemap.

    Silent on failure — a missing or broken sitemap must never abort the
    enclosing feed-discovery run.
    """
    try:
        sitemap_urls = sitemap_mod.discover_sitemaps(site_url, client=client)
    except Exception as exc:
        logger.debug("sitemap discovery failed for %s: %s", site_url, exc)
        return []

    origin = f"{urlparse(site_url).scheme}://{urlparse(site_url).hostname}"
    pages: List[str] = []
    for sm_url in sitemap_urls:
        try:
            urls = sitemap_mod.fetch_sitemap_urls(sm_url, client=client)
        except Exception as exc:
            logger.debug("sitemap fetch failed %s: %s", sm_url, exc)
            continue
        matched = sitemap_mod.urls_matching(urls, sitemap_mod.SERMON_PATH_PATTERNS)
        # Same-origin only — the sitemap of a WP multisite can list other hosts.
        for u in matched:
            if u.startswith(origin):
                pages.append(u)
        if pages:
            # First sitemap with hits is usually enough.
            break
    return pages[:_SITEMAP_MAX_PAGES]


def find_feeds_for_site(
    site_url: str,
    *,
    client: Optional[httpx.Client] = None,
    use_sitemap: bool = True,
    detect_youtube: bool = True,
) -> List[str]:
    """Return candidate feed URLs discovered on a church website.

    With ``use_sitemap=True`` (default) a sitemap-first pre-pass pulls
    sermon/podcast page URLs from ``sitemap.xml`` (or the ``Sitemap:``
    directive in ``robots.txt``) before the legacy ``_CANDIDATE_PATHS``
    probe runs. Feed detection on those pages uses the same
    ``_extract_feed_urls`` scan as the probe path, so nothing new is
    stored — we're just feeding it richer inputs.

    With ``detect_youtube=True`` (default) YouTube channel/handle links
    encountered during the HTML scan are resolved to channel IDs and
    added as ``youtube.com/feeds/videos.xml`` candidates.
    """
    if not site_url:
        return []

    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    )
    candidates: List[str] = []
    fetched_pages: list[tuple[str, str]] = []  # (url, html) for YouTube scan
    try:
        if not _robot_allows(site_url, config.USER_AGENT):
            logger.info("robots.txt disallows %s", site_url)
            return []

        if use_sitemap:
            for page_url in _sitemap_page_candidates(site_url, client):
                html = _fetch(page_url, client)
                if not html:
                    continue
                candidates.extend(_extract_feed_urls(html, page_url))
                fetched_pages.append((page_url, html))
                time.sleep(config.PER_HOST_DELAY_SECONDS)

        for suffix in _CANDIDATE_PATHS:
            url = urljoin(site_url.rstrip("/") + "/", suffix.lstrip("/")) if suffix else site_url
            html = _fetch(url, client)
            if not html:
                continue
            candidates.extend(_extract_feed_urls(html, url))
            fetched_pages.append((url, html))
            time.sleep(config.PER_HOST_DELAY_SECONDS)

        if detect_youtube:
            seen_yt: set[str] = set()
            for page_url, html in fetched_pages:
                for feed_url in youtube_mod.channel_feeds_from_html(
                    html, page_url, client=client,
                ):
                    if feed_url not in seen_yt:
                        seen_yt.add(feed_url)
                        candidates.append(feed_url)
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


def find_feeds_for_sites(
    sites: Iterable[str], *, use_sitemap: bool = True
) -> dict[str, List[str]]:
    out: dict[str, List[str]] = {}
    with httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    ) as client:
        for site in sites:
            out[site] = find_feeds_for_site(site, client=client, use_sitemap=use_sitemap)
    return out
