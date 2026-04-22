"""Crawl a denomination directory page to discover church websites and feeds.

Replaces the brittle CSS-selector approach in ``directories.py`` with broad
link extraction plus smart filtering. Designed to handle the wide variety of
HTML structures used by Australian denomination directories.

Workflow:
    1. Fetch the directory page (and optional follow-up pages via pagination).
    2. Extract every ``<a href>`` link.
    3. Filter out social media, utility, same-domain, and file-download links.
    4. Score remaining candidates (Australian TLDs + church keywords boost).
    5. For each candidate, run the existing ``crawler.find_feeds_for_site``.
    6. Validate feeds, store churches, persist crawl state for resumability.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .. import config, db
from . import crawler, sitemap as sitemap_mod, validators

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Filtering rules
# ---------------------------------------------------------------------------

_REJECT_DOMAINS: frozenset[str] = frozenset({
    "facebook.com", "fb.com", "twitter.com", "x.com",
    "instagram.com", "youtube.com", "youtu.be",
    "linkedin.com", "tiktok.com", "pinterest.com",
    "google.com", "maps.google.com", "apple.com",
    "play.google.com", "apps.apple.com",
    "mailchimp.com", "constantcontact.com",
    "elvanto.com", "planningcenter.com", "planningcenteronline.com",
    "pushpay.com", "tithe.ly", "tithely.com",
    "vimeo.com", "soundcloud.com",
    "wikipedia.org", "wikimedia.org",
    "amazon.com", "ebay.com",
    "wordpress.com", "wordpress.org",
})

_REJECT_EXTENSIONS: frozenset[str] = frozenset({
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp",
    ".mp3", ".mp4", ".wav", ".m4a", ".mov",
    ".zip", ".rar", ".tar", ".gz",
    ".css", ".js", ".ico",
})

_AU_TLDS: tuple[str, ...] = (".org.au", ".com.au", ".net.au", ".asn.au", ".edu.au")

_CHURCH_KEYWORDS: frozenset[str] = frozenset({
    "church", "parish", "chapel", "cathedral",
    "congregation", "assembly", "fellowship",
    "anglican", "baptist", "presbyterian", "uniting",
    "pentecostal", "lutheran", "methodist", "catholic",
    "ministries", "ministry",
})

_NON_CHURCH_KEYWORDS: frozenset[str] = frozenset({
    "news", "blog", "shop", "store", "donate",
    "wikipedia", "newsletter",
})


@dataclass(frozen=True)
class CrawledChurch:
    """A church website URL discovered from a directory page."""
    directory_url: str
    denomination: str
    state: Optional[str]
    church_url: str
    church_name: str
    confidence: float


@dataclass
class CrawlProgress:
    """Live counters for progress reporting."""
    pages_fetched: int = 0
    total_links_found: int = 0
    candidate_churches: int = 0
    feeds_found: int = 0
    feeds_validated: int = 0
    errors: int = 0
    skipped_existing: int = 0


# ---------------------------------------------------------------------------
# Link extraction & filtering
# ---------------------------------------------------------------------------

def extract_all_links(html: str, base_url: str) -> list[tuple[str, str]]:
    """Extract all (href, anchor_text) pairs from HTML.

    Returns absolute URLs only. Deduplicates by URL while preserving order.
    """
    soup = BeautifulSoup(html, "lxml")
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        absolute = urljoin(base_url, href)
        # Strip fragment
        absolute = absolute.split("#", 1)[0]
        if absolute in seen:
            continue
        seen.add(absolute)
        text = (a.get_text() or "").strip()
        out.append((absolute, text))
    return out


def _root_domain(host: str) -> str:
    """Return the root registrable domain (e.g. example.com.au -> example.com.au)."""
    if not host:
        return ""
    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def _score_candidate(host: str, path: str) -> float:
    """Score a candidate URL on confidence it's an Australian church website."""
    score = 0.5
    if any(host.endswith(tld) for tld in _AU_TLDS):
        score += 0.2
    if any(kw in host for kw in _CHURCH_KEYWORDS):
        score += 0.15
    if any(kw in path.lower() for kw in _CHURCH_KEYWORDS):
        score += 0.1
    if any(kw in host for kw in _NON_CHURCH_KEYWORDS):
        score -= 0.2
    return max(0.0, min(1.0, score))


def filter_church_candidates(
    links: list[tuple[str, str]],
    directory_domain: str,
    *,
    denomination: str,
    state: Optional[str] = None,
    directory_url: str = "",
) -> list[CrawledChurch]:
    """Filter raw links to likely church website candidates."""
    directory_root = _root_domain(directory_domain)
    seen_hosts: dict[str, CrawledChurch] = {}

    for url, text in links:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            continue
        host = _root_domain(parsed.hostname or "")
        if not host:
            continue
        # Reject same-domain (nav/footer links)
        if host == directory_root:
            continue
        # Reject known non-church domains
        if any(host == d or host.endswith("." + d) for d in _REJECT_DOMAINS):
            continue
        # Reject file downloads
        path = parsed.path.lower()
        if any(path.endswith(ext) for ext in _REJECT_EXTENSIONS):
            continue

        confidence = _score_candidate(host, parsed.path)
        if confidence < 0.4:
            continue

        # Use the church-website root, not deep links
        church_url = f"{parsed.scheme}://{parsed.hostname}"
        name = text or parsed.hostname or "(unknown)"

        # Keep highest-confidence entry per host
        existing = seen_hosts.get(host)
        if existing is None or confidence > existing.confidence:
            seen_hosts[host] = CrawledChurch(
                directory_url=directory_url,
                denomination=denomination,
                state=state,
                church_url=church_url,
                church_name=name,
                confidence=confidence,
            )

    return sorted(seen_hosts.values(), key=lambda c: -c.confidence)


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------

def detect_pagination(html: str, base_url: str, current_page: int) -> Optional[str]:
    """Return the URL of the next page, or None if not found."""
    soup = BeautifulSoup(html, "lxml")

    # rel="next" link element
    nxt = soup.find("link", rel=lambda v: v and "next" in (v if isinstance(v, list) else [v]))
    if nxt and nxt.get("href"):
        return urljoin(base_url, nxt["href"])

    # Anchor with rel="next"
    for a in soup.find_all("a", rel=True, href=True):
        rels = a.get("rel") or []
        if "next" in rels:
            return urljoin(base_url, a["href"])

    # Anchor text matching "Next" or ">>" or "next page"
    text_patterns = ("next", "next page", "next ›", "›", "»", ">>")
    for a in soup.find_all("a", href=True):
        text = (a.get_text() or "").strip().lower()
        if text in text_patterns:
            return urljoin(base_url, a["href"])

    # Anchor href matching ?page=N+1 or /page/N+1
    next_page = current_page + 1
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if (
            f"page={next_page}" in href
            or f"/page/{next_page}" in href
            or f"start={next_page * 10}" in href
        ):
            return urljoin(base_url, href)

    return None


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------

def fetch_page(url: str, client: httpx.Client) -> Optional[str]:
    """Fetch a directory page and return its HTML, or None on failure."""
    try:
        resp = client.get(url, follow_redirects=True)
    except httpx.HTTPError as exc:
        logger.warning("Directory fetch failed %s: %s", url, exc)
        return None
    if resp.status_code >= 400:
        logger.warning("Directory %s returned HTTP %d", url, resp.status_code)
        return None
    ctype = resp.headers.get("content-type", "").lower()
    if "html" not in ctype:
        logger.warning("Directory %s returned non-HTML content-type: %s", url, ctype)
        return None
    return resp.text


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _sitemap_directory_candidates(
    url: str,
    denomination: str,
    state: Optional[str],
    directory_domain: str,
    client: httpx.Client,
) -> list[CrawledChurch]:
    """Pull parish-path URLs from the directory site's sitemap.

    Returns an empty list on any failure — a broken sitemap should never
    short-circuit the HTML-anchor crawl that's already running.
    """
    try:
        sitemap_urls = sitemap_mod.discover_sitemaps(url, client=client)
    except Exception as exc:
        logger.debug("sitemap discovery failed for %s: %s", url, exc)
        return []

    collected: list[str] = []
    for sm_url in sitemap_urls:
        try:
            urls = sitemap_mod.fetch_sitemap_urls(sm_url, client=client)
        except Exception as exc:
            logger.debug("sitemap fetch failed %s: %s", sm_url, exc)
            continue
        matched = sitemap_mod.urls_matching(urls, sitemap_mod.PARISH_PATH_PATTERNS)
        if matched:
            collected.extend(matched)
            # First sitemap with parish hits is usually enough.
            break

    if not collected:
        return []

    # filter_church_candidates wants (url, anchor_text) tuples; sitemap URLs
    # have no anchor text so we pass "". Scoring uses host/path only.
    fake_links = [(u, "") for u in collected]
    return filter_church_candidates(
        fake_links,
        directory_domain,
        denomination=denomination,
        state=state,
        directory_url=url,
    )


def crawl_directory(
    url: str,
    denomination: str,
    *,
    state: Optional[str] = None,
    max_pages: int = 20,
    use_sitemap: bool = True,
    client: Optional[httpx.Client] = None,
) -> list[CrawledChurch]:
    """Crawl a directory page (with pagination) and extract church candidates.

    When ``use_sitemap=True`` (default) the directory site's ``sitemap.xml``
    is also consulted as a supplementary source of candidate URLs. This
    catches listings that a site publishes via sitemap but not via HTML
    navigation anchors.
    """
    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    )
    try:
        directory_domain = urlparse(url).hostname or ""
        all_candidates: dict[str, CrawledChurch] = {}
        current_url = url
        page_num = 1

        while current_url and page_num <= max_pages:
            logger.info("[crawl-directory] fetching page %d: %s", page_num, current_url)
            html = fetch_page(current_url, client)
            if not html:
                break

            links = extract_all_links(html, current_url)
            logger.info("[crawl-directory] extracted %d links from page %d", len(links), page_num)

            candidates = filter_church_candidates(
                links,
                directory_domain,
                denomination=denomination,
                state=state,
                directory_url=url,
            )
            for c in candidates:
                key = _root_domain(urlparse(c.church_url).hostname or "")
                if key not in all_candidates or c.confidence > all_candidates[key].confidence:
                    all_candidates[key] = c

            logger.info(
                "[crawl-directory] page %d -> %d candidate churches (cumulative %d)",
                page_num, len(candidates), len(all_candidates),
            )

            next_url = detect_pagination(html, current_url, page_num)
            if not next_url or next_url == current_url:
                break
            current_url = next_url
            page_num += 1
            time.sleep(config.PER_HOST_DELAY_SECONDS)

        if use_sitemap:
            sitemap_hits = _sitemap_directory_candidates(
                url, denomination, state, directory_domain, client
            )
            logger.info(
                "[crawl-directory] sitemap added %d candidate(s)", len(sitemap_hits)
            )
            for c in sitemap_hits:
                key = _root_domain(urlparse(c.church_url).hostname or "")
                if key not in all_candidates or c.confidence > all_candidates[key].confidence:
                    all_candidates[key] = c

        return sorted(all_candidates.values(), key=lambda c: -c.confidence)
    finally:
        if owns_client:
            client.close()


def crawl_and_discover(
    conn,
    url: str,
    denomination: str,
    *,
    state: Optional[str] = None,
    max_pages: int = 20,
    resume: bool = True,
    dry_run: bool = False,
    use_sitemap: bool = True,
    progress_callback: Optional[Callable[[CrawlProgress], None]] = None,
) -> CrawlProgress:
    """Full pipeline: crawl directory, find feeds, validate, store.

    If resume=True, skips church URLs already processed for this directory_url.
    When ``use_sitemap=True`` (default) both the directory-level listing pass
    and each church-level feed probe consult sitemap.xml as a supplementary
    source.
    """
    progress = CrawlProgress()

    # Step 1: discover candidate church URLs
    with httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    ) as client:
        candidates = crawl_directory(
            url,
            denomination,
            state=state,
            max_pages=max_pages,
            use_sitemap=use_sitemap,
            client=client,
        )

    progress.candidate_churches = len(candidates)
    progress.pages_fetched = max_pages  # approximate; set in crawl_directory logging
    logger.info(
        "[crawl-directory] found %d candidate churches from %s",
        len(candidates), url,
    )

    if not candidates:
        return progress

    # Step 2: skip already-processed if resume
    processed = db.get_processed_church_urls(conn, url) if resume else set()
    if processed:
        logger.info("[crawl-directory] %d URLs already processed, skipping", len(processed))

    # Step 3: probe each church website for feeds
    with httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    ) as client:
        for c in candidates:
            if c.church_url in processed:
                progress.skipped_existing += 1
                continue

            try:
                feed_urls = crawler.find_feeds_for_site(
                    c.church_url, client=client, use_sitemap=use_sitemap,
                )
            except Exception as exc:
                logger.warning("Crawl error for %s: %s", c.church_url, exc)
                progress.errors += 1
                if not dry_run:
                    db.upsert_crawl_state(conn, {
                        "directory_url": c.directory_url,
                        "denomination": c.denomination,
                        "state": c.state,
                        "church_url": c.church_url,
                        "church_name": c.church_name,
                        "status": "error",
                        "error_detail": str(exc)[:500],
                        "processed_at": _now_iso(),
                    })
                continue

            if not feed_urls:
                if not dry_run:
                    db.upsert_crawl_state(conn, {
                        "directory_url": c.directory_url,
                        "denomination": c.denomination,
                        "state": c.state,
                        "church_url": c.church_url,
                        "church_name": c.church_name,
                        "status": "no_feeds",
                        "processed_at": _now_iso(),
                    })
                continue

            progress.feeds_found += len(feed_urls)
            validated_for_church: list[str] = []

            for feed_url in feed_urls:
                try:
                    result = validators.validate_feed(feed_url, recency_days=365 * 3)
                except Exception as exc:
                    logger.warning("Validation error for %s: %s", feed_url, exc)
                    progress.errors += 1
                    continue

                if not result.is_valid:
                    logger.debug("Rejected feed %s: %s", feed_url, result.reason)
                    continue

                progress.feeds_validated += 1
                validated_for_church.append(feed_url)

                if dry_run:
                    logger.info(
                        "[dry-run] would add: %s (%s) feed=%s",
                        c.church_name, c.denomination, feed_url,
                    )
                    continue

                # Store the church
                church_data = {
                    "name": result.feed_title or c.church_name,
                    "denomination": c.denomination,
                    "website": c.church_url,
                    "rss_feed_url": feed_url,
                    "state": c.state,
                    "country": "Australia",
                    "feed_type": "australian_church",
                }
                db.upsert_church(conn, church_data)
                db.record_feed_candidate(
                    conn, feed_url, f"directory_crawler:{c.denomination}",
                    notes=c.church_name,
                )

            # Update crawl_state
            if not dry_run:
                db.upsert_crawl_state(conn, {
                    "directory_url": c.directory_url,
                    "denomination": c.denomination,
                    "state": c.state,
                    "church_url": c.church_url,
                    "church_name": c.church_name,
                    "status": "feeds_found" if validated_for_church else "no_feeds",
                    "feed_urls": json.dumps(validated_for_church) if validated_for_church else None,
                    "processed_at": "datetime_now",
                })
                conn.commit()

            if progress_callback:
                progress_callback(progress)

    return progress
