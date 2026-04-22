"""Scrape the Podbean Christianity category for Australian church podcasts.

Workstream 4 of the expansion plan. Podbean hosts thousands of church
podcast feeds and has a public browse page for the Christianity
subcategory. The pages are server-rendered (no JS) and list podcast
cards with a title, author, and link to the Podbean hosted page; the
RSS feed URL is a straight derivation of the Podbean subdomain.

This scraper is best-effort — the markup has changed over the years
and we fall back to regex extraction if the CSS selectors miss.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .. import config

logger = logging.getLogger(__name__)

DEFAULT_CATEGORY_URL = "https://www.podbean.com/podcast-category/religion-christianity"

# Podbean subdomains follow the pattern {slug}.podbean.com. The per-episode
# RSS feed sits at the subdomain root with a /feed.xml suffix.
_PODBEAN_SUBDOMAIN_RE = re.compile(
    r"https?://([a-z0-9-]+)\.podbean\.com", re.IGNORECASE
)


@dataclass
class PodbeanPodcast:
    """A podcast card extracted from the Podbean category page."""
    title: str
    author: Optional[str]
    podcast_url: str  # Link to the Podbean hosted page
    feed_url: str  # Derived {slug}.podbean.com/feed.xml


def _derive_feed_url(podcast_url: str) -> Optional[str]:
    """Return {slug}.podbean.com/feed.xml for a Podbean URL, if derivable."""
    match = _PODBEAN_SUBDOMAIN_RE.match(podcast_url)
    if not match:
        return None
    slug = match.group(1)
    if slug in {"www", "feeds"}:
        # Podbean's own pages — not a podcast host.
        return None
    return f"https://{slug}.podbean.com/feed.xml"


def parse_category_page(html: str, base_url: str = DEFAULT_CATEGORY_URL) -> list[PodbeanPodcast]:
    """Return podcasts listed on a Podbean category page."""
    soup = BeautifulSoup(html, "lxml")
    podcasts: list[PodbeanPodcast] = []
    seen: set[str] = set()

    for card in soup.find_all(["div", "li", "article"]):
        link = card.find("a", href=True)
        if not link:
            continue
        href = link.get("href", "")
        absolute = urljoin(base_url, href)
        feed_url = _derive_feed_url(absolute)
        if not feed_url:
            continue
        if feed_url in seen:
            continue

        title = (link.get_text() or "").strip() or (link.get("title") or "").strip()
        if not title:
            continue

        author_tag = card.find(class_=re.compile(r"author|owner|by", re.IGNORECASE))
        author = (author_tag.get_text().strip() if author_tag else None)

        seen.add(feed_url)
        podcasts.append(PodbeanPodcast(
            title=title,
            author=author,
            podcast_url=absolute,
            feed_url=feed_url,
        ))

    # Regex fallback for markup changes — catches any remaining subdomains.
    for match in _PODBEAN_SUBDOMAIN_RE.finditer(html):
        slug = match.group(1)
        if slug in {"www", "feeds"}:
            continue
        feed_url = f"https://{slug}.podbean.com/feed.xml"
        if feed_url in seen:
            continue
        seen.add(feed_url)
        podcasts.append(PodbeanPodcast(
            title=slug,
            author=None,
            podcast_url=f"https://{slug}.podbean.com/",
            feed_url=feed_url,
        ))

    return podcasts


def fetch_category(
    category_url: str = DEFAULT_CATEGORY_URL,
    *,
    max_pages: int = 5,
    client: Optional[httpx.Client] = None,
) -> list[PodbeanPodcast]:
    """Fetch a Podbean category page and up to ``max_pages`` paginations."""
    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    )
    all_podcasts: list[PodbeanPodcast] = []
    seen: set[str] = set()

    try:
        for page_idx in range(1, max_pages + 1):
            url = category_url if page_idx == 1 else f"{category_url}?page={page_idx}"
            try:
                resp = client.get(url, follow_redirects=True)
            except httpx.HTTPError as exc:
                logger.warning("podbean fetch failed %s: %s", url, exc)
                break
            if resp.status_code >= 400:
                break

            fresh = parse_category_page(resp.text, base_url=url)
            if not fresh:
                break
            added = 0
            for p in fresh:
                if p.feed_url in seen:
                    continue
                seen.add(p.feed_url)
                all_podcasts.append(p)
                added += 1
            if added == 0:
                break
    finally:
        if owns_client:
            client.close()

    return all_podcasts


def match_podcasts_to_church(
    podcasts: Iterable[PodbeanPodcast],
    *,
    church_name: str,
    city: Optional[str] = None,
) -> Optional[PodbeanPodcast]:
    """Return the first Podbean podcast whose title/author plausibly matches.

    Very conservative — requires token-overlap on the church name (minus
    stopwords) to avoid matching "St Paul's" to every St Paul's worldwide.
    """
    name_tokens = [
        t.lower()
        for t in re.split(r"\W+", church_name or "")
        if t and t.lower() not in {"the", "of", "and", "a", "st", "saint", "church", "parish"}
    ]
    if not name_tokens:
        return None

    for p in podcasts:
        title_low = (p.title or "").lower()
        if not all(t in title_low for t in name_tokens):
            continue
        if city and city.lower() not in title_low and city.lower() not in (p.author or "").lower():
            # Require a city match only when provided; otherwise accept the
            # name-only match (some church podcast titles omit the city).
            continue
        return p
    return None
