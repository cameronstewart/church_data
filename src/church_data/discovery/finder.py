"""Find Australian church sermon podcast feeds via multiple strategies.

Strategies:
1. Podcast Index API (free, open) -- search by keyword + region
2. iTunes Search API -- search Apple Podcasts catalogue
3. Known podcast platform search -- Podbean, Buzzsprout, etc.
4. Church network site crawling -- denomination umbrella sites
5. Direct URL probing -- given a church website, probe common feed paths

Results are validated via discovery.validators before being stored.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urljoin, urlparse

import httpx

from .. import config
from . import validators

logger = logging.getLogger(__name__)

# Search terms that surface Australian church sermon podcasts.
# Grouped: generic, city/region, denomination, supplementary.
_SEARCH_QUERIES = [
    # Generic
    "australian church sermons",
    "church sermon podcast australia",
    "church preaching podcast australia",
    "bible teaching podcast australian church",
    # NSW
    "sunday sermon sydney",
    "church sermons newcastle nsw",
    "church sermons wollongong",
    "church sermon central coast nsw",
    # VIC
    "church sermons melbourne",
    "church sermon geelong",
    "church sermon ballarat",
    # QLD
    "church sermon brisbane",
    "church sermon gold coast",
    "church sermon townsville",
    "church sermon cairns queensland",
    "church sermon sunshine coast",
    # WA
    "church sermon perth",
    "church sermon western australia",
    "church sermon fremantle",
    # SA
    "church sermon adelaide",
    "church sermon south australia",
    # TAS
    "church sermon tasmania",
    "church sermon hobart",
    "church sermon launceston",
    # NT
    "church sermon darwin",
    "church sermon northern territory",
    # ACT
    "church sermon canberra",
    # Denominations (national)
    "reformed sermon podcast australia",
    "anglican sermon podcast australia",
    "baptist sermon podcast australia",
    "pentecostal sermon podcast australia",
    "presbyterian sermon podcast australia",
    "church of christ sermon australia",
    "uniting church sermon podcast",
    "lutheran sermon podcast australia",
    "catholic homily podcast australia",
    "salvation army sermon australia",
    "hillsong church sermon",
    "c3 church sermon podcast",
    # Supplementary
    "weekly sermon podcast australia",
    "church teaching series australia",
    "expository preaching australia",
]

# Known Australian church RSS feeds.
# Populated dynamically after validation -- curated entries that fail
# validation are removed to keep this list honest. Add new entries only
# after confirming they resolve and pass validators.validate_feed().
_KNOWN_FEEDS: list[dict[str, str]] = []


@dataclass
class FoundFeed:
    """A discovered feed URL with metadata about where it came from."""
    url: str
    source: str
    church_name: Optional[str] = None
    denomination: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: str = "Australia"


@dataclass
class FinderStats:
    """Counters from a feed-finding run."""
    itunes_searched: int = 0
    itunes_found: int = 0
    known_probed: int = 0
    known_valid: int = 0
    probe_searched: int = 0
    probe_found: int = 0
    total_validated: int = 0
    total_rejected: int = 0
    errors: int = 0


def search_itunes(
    query: str,
    *,
    country: str = "AU",
    limit: int = 50,
    client: Optional[httpx.Client] = None,
) -> List[FoundFeed]:
    """Search Apple Podcasts for church sermon feeds.

    Uses the public iTunes Search API which returns podcast metadata
    including the feedUrl field.
    """
    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    )
    results: List[FoundFeed] = []
    try:
        params = {
            "term": query,
            "country": country,
            "media": "podcast",
            "entity": "podcast",
            "limit": limit,
        }
        try:
            resp = client.get(
                "https://itunes.apple.com/search",
                params=params,
                follow_redirects=True,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("iTunes search failed for '%s': %s", query, exc)
            return results

        data = resp.json()
        for item in data.get("results", []):
            feed_url = item.get("feedUrl")
            if not feed_url:
                continue
            artist = item.get("artistName", "")
            name = item.get("collectionName") or item.get("trackName") or artist
            results.append(
                FoundFeed(
                    url=feed_url,
                    source=f"itunes:{query}",
                    church_name=name,
                )
            )
    finally:
        if owns_client:
            client.close()
    return results


def search_podcast_index(
    query: str,
    *,
    api_key: Optional[str] = None,
    api_secret: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> List[FoundFeed]:
    """Search the Podcast Index API (podcastindex.org) for feeds.

    Requires a free API key from https://podcastindex.org/developer.
    If no key is provided, checks PODCAST_INDEX_KEY and PODCAST_INDEX_SECRET
    environment variables.
    """
    import hashlib
    import os

    api_key = api_key or os.environ.get("PODCAST_INDEX_KEY")
    api_secret = api_secret or os.environ.get("PODCAST_INDEX_SECRET")
    if not api_key or not api_secret:
        logger.debug("Podcast Index: no API credentials, skipping")
        return []

    owns_client = client is None
    client = client or httpx.Client(timeout=config.HTTP_TIMEOUT)
    results: List[FoundFeed] = []
    try:
        epoch = str(int(time.time()))
        auth_hash = hashlib.sha1(
            f"{api_key}{api_secret}{epoch}".encode()
        ).hexdigest()
        headers = {
            "User-Agent": config.USER_AGENT,
            "X-Auth-Date": epoch,
            "X-Auth-Key": api_key,
            "Authorization": auth_hash,
        }
        try:
            resp = client.get(
                "https://api.podcastindex.org/api/1.0/search/byterm",
                params={"q": query, "max": 100},
                headers=headers,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("Podcast Index search failed for '%s': %s", query, exc)
            return results

        data = resp.json()
        for feed in data.get("feeds", []):
            url = feed.get("url") or feed.get("originalUrl")
            if not url:
                continue
            results.append(
                FoundFeed(
                    url=url,
                    source=f"podcastindex:{query}",
                    church_name=feed.get("title"),
                )
            )
    finally:
        if owns_client:
            client.close()
    return results


def probe_known_feeds(
    *,
    client: Optional[httpx.Client] = None,
) -> List[FoundFeed]:
    """Probe the curated list of known Australian church feeds."""
    results: List[FoundFeed] = []
    for entry in _KNOWN_FEEDS:
        results.append(
            FoundFeed(
                url=entry["url"],
                source="known-curated",
                church_name=entry.get("name"),
                denomination=entry.get("denomination"),
                city=entry.get("city"),
                state=entry.get("state"),
            )
        )
    return results


def probe_website_feeds(
    website_url: str,
    *,
    client: Optional[httpx.Client] = None,
) -> List[FoundFeed]:
    """Probe common feed paths on a church website.

    Tries common sermon/podcast RSS paths and checks for link[rel=alternate]
    tags in HTML responses.
    """
    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    )
    feed_paths = [
        "/feed/podcast",
        "/feed/podcast/",
        "/podcast/feed",
        "/sermons/feed",
        "/feed",
        "/feed/",
        "/rss",
        "/rss.xml",
        "/podcast.xml",
        "/itunes.rss",
        "/podcast?format=rss",
        "/sermons?format=rss",
    ]
    results: List[FoundFeed] = []
    base = website_url.rstrip("/")

    try:
        for path in feed_paths:
            url = base + path
            try:
                resp = client.get(url, follow_redirects=True, timeout=10.0)
            except httpx.HTTPError:
                continue

            if resp.status_code >= 400:
                continue

            ctype = resp.headers.get("content-type", "").lower()
            if any(t in ctype for t in ("xml", "rss", "atom")):
                results.append(
                    FoundFeed(
                        url=str(resp.url),
                        source=f"probe:{website_url}",
                    )
                )
            time.sleep(config.PER_HOST_DELAY_SECONDS)
    finally:
        if owns_client:
            client.close()

    # Deduplicate by final URL.
    seen: set[str] = set()
    unique: List[FoundFeed] = []
    for f in results:
        if f.url not in seen:
            seen.add(f.url)
            unique.append(f)
    return unique


def run_finder(
    *,
    include_itunes: bool = True,
    include_known: bool = True,
    include_podcast_index: bool = True,
    itunes_queries: Optional[List[str]] = None,
    validate: bool = True,
    max_itunes_queries: int = 8,
) -> tuple[List[FoundFeed], FinderStats]:
    """Run all feed-finding strategies and return validated feeds.

    Returns a tuple of (validated_feeds, stats).
    """
    stats = FinderStats()
    all_found: List[FoundFeed] = []
    seen_urls: set[str] = set()

    queries = itunes_queries or _SEARCH_QUERIES[:max_itunes_queries]

    with httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    ) as client:
        # Strategy 1: iTunes search.
        if include_itunes:
            for query in queries:
                stats.itunes_searched += 1
                try:
                    feeds = search_itunes(query, client=client)
                except Exception as exc:
                    logger.warning("iTunes search error for '%s': %s", query, exc)
                    stats.errors += 1
                    continue
                for f in feeds:
                    if f.url not in seen_urls:
                        seen_urls.add(f.url)
                        all_found.append(f)
                        stats.itunes_found += 1
                # Be polite to the iTunes API.
                time.sleep(2.0)

        # Strategy 2: Podcast Index API.
        if include_podcast_index:
            pi_queries = [
                "australian church sermons",
                "church sermon sydney",
                "church sermon melbourne",
                "church sermon brisbane",
                "church sermon perth",
                "church sermon adelaide",
            ]
            for query in pi_queries:
                try:
                    feeds = search_podcast_index(query, client=client)
                except Exception as exc:
                    logger.warning("Podcast Index error for '%s': %s", query, exc)
                    stats.errors += 1
                    continue
                for f in feeds:
                    if f.url not in seen_urls:
                        seen_urls.add(f.url)
                        all_found.append(f)
                time.sleep(1.0)

        # Strategy 3: Known curated feeds.
        if include_known:
            known = probe_known_feeds(client=client)
            for f in known:
                stats.known_probed += 1
                if f.url not in seen_urls:
                    seen_urls.add(f.url)
                    all_found.append(f)

    # Validate all candidates.
    validated: List[FoundFeed] = []
    if validate:
        for f in all_found:
            try:
                result = validators.validate_feed(f.url, recency_days=365 * 3)
                if result.is_valid:
                    stats.total_validated += 1
                    if not f.church_name and result.feed_title:
                        f.church_name = result.feed_title
                    validated.append(f)
                    logger.info(
                        "Validated: %s (%s) -- %d entries, %d keyword hits",
                        f.church_name or f.url,
                        f.source,
                        result.entry_count,
                        result.keyword_hits,
                    )
                else:
                    stats.total_rejected += 1
                    logger.debug(
                        "Rejected: %s -- %s",
                        f.url,
                        result.reason,
                    )
            except Exception as exc:
                logger.warning("Validation error for %s: %s", f.url, exc)
                stats.errors += 1
        if include_known:
            stats.known_valid = sum(
                1 for f in validated if f.source == "known-curated"
            )
    else:
        validated = all_found

    return validated, stats
