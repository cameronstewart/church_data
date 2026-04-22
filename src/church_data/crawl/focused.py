"""Targeted per-category crawl of a church website.

Unlike ``crawl_site`` which walks the entire site, this module crawls only
the high-value pages for our domain:

  - **sermons**   — ``/sermons``, ``/messages``, ``/teaching``, ``/listen``,
    ``/media``, ``/audio``, ``/talks``, ``/weekly``, ``/archive``,
    ``/podcast``.
  - **beliefs**   — ``/beliefs``, ``/what-we-believe``,
    ``/statement-of-faith``, ``/doctrine``, ``/theology``, ``/values``,
    ``/convictions``.
  - **governance** — ``/governance``, ``/constitution``, ``/council``,
    ``/board``, ``/trustees``, ``/elders``, ``/structure``, ``/polity``.
  - **staff**     — ``/staff``, ``/team``, ``/people``, ``/pastors``,
    ``/ministers``, ``/meet-the-team``, ``/who-we-are``, ``/leadership``.
  - **about**     — ``/about``, ``/about-us``, ``/our-story``, ``/history``,
    ``/mission``, ``/vision``.

Candidate URLs come from: the homepage ``<a href>`` links (incl. ``<nav>``),
``llms-full.txt`` / ``llms.txt`` (if present), and the site's sitemap. URLs
are classified by path keywords, HEAD-probed to drop 4xx/5xx, and the live
set is browser-rendered via crawl4ai's ``arun_many``.

Result folder layout (one folder per domain, stable across re-crawls)::

    {out_root}/{domain}/
        crawl.json                 # latest run summary
        crawl-history.jsonl        # append-only, one JSON line per attempt
        provenance/
            {YYYY-MM-DDTHHMM}/     # one subfolder per crawl run
                robots.txt
                llms.txt
                llms-full.txt
                sitemap-00.xml
        homepage/
            index.md
            index.html             # sibling, if keep_raw=True
        sermons/
            {slug}.md
            {slug}.html            # sibling, if keep_raw=True
        beliefs/
        governance/
        staff/
        about/
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urldefrag, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .site import (
    _DEAD_END_PATH_PATTERNS,
    _LLMS_TXT_PATHS,
    _links_from_crawl_result,
    _persist_page,
    clean_markdown,
    discover_seed_urls,
    url_to_filename,
)
from ..discovery import sitemap as sitemap_mod

logger = logging.getLogger(__name__)


HOMEPAGE_CATEGORY = "homepage"


def domain_slug(base_url: str) -> str:
    """Return a clean folder-safe domain slug.

    Strips the scheme, any userinfo, the port, leading ``www.``, and any
    path so ``https://www.balgowlahanglican.com.au/`` becomes
    ``balgowlahanglican.com.au``. CNAME / host fingerprints live in
    ``site_dns`` if we need the original form back.
    """
    host = (urlparse(base_url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host or "site"


# Category name -> (path-keyword patterns, per-category page cap).
# A URL matches a category when any of the path keywords appears as a
# substring of the URL's path segment. Per-category caps stop calendar-like
# sections from blowing the crawl budget.
CATEGORY_PATTERNS: dict[str, tuple[tuple[str, ...], int]] = {
    HOMEPAGE_CATEGORY: (("/__homepage__",), 1),  # matched manually, never via classify()
    "sermons": (
        (
            "/sermon", "/message", "/teaching", "/listen", "/media",
            "/audio", "/video", "/talk", "/weekly", "/archive", "/podcast",
            "/watch",
        ),
        30,  # Cap at 30 sermon-like pages; homepage/index + recent list.
    ),
    "beliefs": (
        (
            "/belief", "/what-we-believe", "/statement-of-faith",
            "/doctrine", "/theology", "/values", "/convictions",
            "/our-faith", "/confession",
        ),
        10,
    ),
    "governance": (
        (
            "/governance", "/constitution", "/council", "/board",
            "/trustee", "/elder", "/structure", "/polity", "/policies",
        ),
        10,
    ),
    "staff": (
        (
            "/staff", "/team", "/pastor", "/minister", "/leadership",
            "/people", "/meet-", "/who-we-are", "/our-team",
        ),
        15,
    ),
    "about": (
        (
            "/about", "/our-story", "/history", "/mission", "/vision",
            "/who-are-we",
        ),
        5,
    ),
}


@dataclass
class FocusedCrawlResult:
    base_url: str
    output_dir: Optional[Path] = None
    status: str = "pending"
    pages_crawled: int = 0
    pages_failed: int = 0
    bytes_written: int = 0
    had_sitemap: bool = False
    duration_s: float = 0.0
    error: Optional[str] = None
    categories: dict[str, int] = field(default_factory=dict)
    feeds_found: list[str] = field(default_factory=list)


def _safe_write(path: Path, body: bytes) -> bool:
    """Write ``body`` to ``path`` creating parents. Silent on failure."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return True
    except Exception as exc:
        logger.debug("failed to write %s: %s", path, exc)
        return False


def _save_provenance(
    base_url: str,
    raw_dir: Path,
    *,
    http_timeout: float = 15.0,
) -> dict:
    """Fetch and save robots.txt, llms(.full).txt, sitemap(s) to ``raw_dir``.

    Returns a small summary dict (for _meta.json): bytes written per kind.
    Always safe — errors on a single file don't abort the crawl.
    """
    origin = base_url.rstrip("/")
    summary: dict = {
        "robots_txt": 0, "llms_txt": 0, "llms_full_txt": 0, "sitemaps": [],
    }
    raw_dir.mkdir(parents=True, exist_ok=True)

    # robots.txt
    try:
        resp = httpx.get(
            origin + "/robots.txt",
            follow_redirects=True, timeout=http_timeout,
        )
        if resp.status_code < 400 and resp.content:
            if _safe_write(raw_dir / "robots.txt", resp.content):
                summary["robots_txt"] = len(resp.content)
    except Exception as exc:
        logger.debug("robots.txt fetch failed %s: %s", origin, exc)

    # llms-full.txt, llms.txt (if either exists)
    for path in _LLMS_TXT_PATHS:
        try:
            resp = httpx.get(
                origin + path, follow_redirects=True, timeout=http_timeout,
            )
        except Exception:
            continue
        if resp.status_code >= 400 or not resp.content:
            continue
        ctype = resp.headers.get("content-type", "").lower()
        body = resp.text or ""
        if "html" in ctype or "<html" in body[:500].lower():
            continue
        name = path.lstrip("/")
        if _safe_write(raw_dir / name, resp.content):
            key = "llms_full_txt" if "full" in path else "llms_txt"
            summary[key] = len(resp.content)

    # sitemap(s). Save every fetchable sitemap — an index file plus each
    # of its children — so WordPress / Yoast multi-sitemap layouts
    # (``post-sitemap.xml``, ``page-sitemap.xml``, ``tag-sitemap.xml`` ...)
    # are all preserved for forensic re-parsing.
    try:
        with httpx.Client(
            timeout=http_timeout, follow_redirects=True,
            headers={"User-Agent": "church-data/0.1 (+provenance)"},
        ) as client:
            sm_urls = list(sitemap_mod.discover_sitemaps(base_url, client=client))
            seen_urls: set[str] = set()
            saved_idx = 0

            def _save_one(url: str) -> Optional[bytes]:
                nonlocal saved_idx
                if url in seen_urls:
                    return None
                seen_urls.add(url)
                try:
                    resp = client.get(url)
                except Exception:
                    return None
                if resp.status_code >= 400 or not resp.content:
                    return None
                ctype = resp.headers.get("content-type", "").lower()
                if not ("xml" in ctype or "gzip" in ctype
                        or url.endswith((".xml", ".xml.gz"))):
                    return None
                suffix = ".xml.gz" if url.endswith(".gz") else ".xml"
                slug = f"sitemap_{saved_idx:02d}{suffix}"
                if not _safe_write(raw_dir / slug, resp.content):
                    return None
                summary["sitemaps"].append({
                    "url": url, "bytes": len(resp.content), "file": slug,
                })
                saved_idx += 1
                return resp.content

            # First pass: save every top-level sitemap URL. If any is a
            # sitemap-index, enqueue the child <loc>s for a second pass.
            import re as _re

            child_urls: list[str] = []
            for sm_url in sm_urls:
                body = _save_one(sm_url)
                if body is None:
                    continue
                try:
                    text = body.decode("utf-8", "replace")
                except Exception:
                    text = ""
                # Only expand sitemap-index into children once.
                if "<sitemapindex" in text.lower():
                    child_urls.extend(
                        _re.findall(r"<loc>\s*(https?://[^<]+?)\s*</loc>", text)
                    )

            for child in child_urls:
                _save_one(child)
    except Exception as exc:
        logger.debug("sitemap save failed for %s: %s", base_url, exc)

    return summary


def _homepage_links(base_url: str, http_timeout: float = 15.0) -> set[str]:
    """Pull every ``<a href>`` from the homepage (inc. nav)."""
    out: set[str] = set()
    try:
        resp = httpx.get(base_url, follow_redirects=True, timeout=http_timeout)
        resp.raise_for_status()
    except Exception as exc:
        logger.debug("homepage fetch failed %s: %s", base_url, exc)
        return out
    try:
        soup = BeautifulSoup(resp.text, "lxml")
    except Exception as exc:
        logger.debug("homepage parse failed %s: %s", base_url, exc)
        return out

    final_url = str(resp.url) if resp.url else base_url
    base_host = (urlparse(final_url).hostname or "").lower()
    for tag in soup.find_all("a", href=True):
        href = (tag.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        abs_url = urljoin(final_url, href)
        parsed = urlparse(abs_url)
        if parsed.hostname and parsed.hostname.lower() != base_host:
            continue
        out.add(urldefrag(abs_url)[0])
    return out


def classify(url: str) -> Optional[str]:
    """Return the first matching category name for ``url``, or None."""
    path = (urlparse(url).path or "").lower()
    if any(pat in path for pat in _DEAD_END_PATH_PATTERNS):
        return None
    for category, (patterns, _cap) in CATEGORY_PATTERNS.items():
        for pat in patterns:
            if pat in path:
                return category
    return None


def _category_subfolder_dir(run_dir: Path, category: str) -> Path:
    sub = run_dir / category
    sub.mkdir(parents=True, exist_ok=True)
    return sub


def select_candidate_urls(
    base_url: str,
    *,
    http_timeout: float = 15.0,
) -> tuple[dict[str, list[str]], bool]:
    """Build a per-category shortlist of candidate URLs for a site.

    Combines: homepage links, llms.txt / sitemap URLs (via
    ``discover_seed_urls``). Classifies each into categories and applies
    per-category caps. Returns ``({category: [urls]}, had_sitemap)``.
    """
    homepage_urls = _homepage_links(base_url, http_timeout=http_timeout)
    seed_urls, source = discover_seed_urls(base_url, http_timeout=http_timeout)
    had_sitemap = source in ("sitemap", "llms.txt", "llms-full.txt")

    all_candidates: set[str] = set(homepage_urls)
    for u in seed_urls:
        all_candidates.add(urldefrag(u)[0])

    per_category: dict[str, list[str]] = {k: [] for k in CATEGORY_PATTERNS}
    # The homepage is always crawled (first). classify() doesn't recognise
    # the apex "/" path because every category pattern has a real keyword,
    # so we insert it manually here.
    per_category[HOMEPAGE_CATEGORY] = [base_url.rstrip("/") + "/"]

    for url in sorted(all_candidates):
        cat = classify(url)
        if not cat:
            continue
        if len(per_category[cat]) < CATEGORY_PATTERNS[cat][1]:
            per_category[cat].append(url)
    return per_category, had_sitemap


def _head_probe(url: str, client: httpx.Client) -> bool:
    """Return True if ``url`` looks fetchable (HEAD or GET returns < 400)."""
    try:
        resp = client.head(url, follow_redirects=True)
        if resp.status_code < 400:
            return True
        # Some servers disallow HEAD; fall back to a cheap GET range.
        if resp.status_code in (405, 501):
            resp = client.get(url, follow_redirects=True, headers={"Range": "bytes=0-1023"})
            return resp.status_code < 400
    except Exception:
        return False
    return False


def _probe_and_trim(
    per_category: dict[str, list[str]],
    *,
    http_timeout: float = 10.0,
) -> dict[str, list[str]]:
    """HEAD-probe candidates and drop dead ones."""
    all_urls = [u for urls in per_category.values() for u in urls]
    if not all_urls:
        return per_category
    alive: set[str] = set()
    with httpx.Client(
        timeout=http_timeout,
        follow_redirects=True,
        headers={"User-Agent": "church-data/0.1 focused-crawl"},
    ) as client:
        for u in all_urls:
            if _head_probe(u, client):
                alive.add(u)
    return {
        cat: [u for u in urls if u in alive]
        for cat, urls in per_category.items()
    }


async def crawl_site_focused(
    base_url: str,
    out_dir: Path,
    *,
    categories: Optional[tuple[str, ...]] = None,
    keep_images: bool = True,
    keep_raw: bool = False,
    timeout: int = 30,
    max_concurrent: int = 5,
    memory_threshold_percent: float = 70.0,
    probe_live: bool = True,
) -> FocusedCrawlResult:
    """Crawl the targeted category pages for one site.

    Reuses ``discovery.sitemap`` + the homepage + ``llms.txt`` for candidate
    URL discovery, then runs a single ``arun_many`` pass over the filtered
    shortlist. Per-category output lands in its own subfolder under
    ``{out_dir}/{domain}_{YYYY-MM-DDTHHMM}/``.
    """
    from crawl4ai import (
        AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig,
        MemoryAdaptiveDispatcher,
    )
    from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator

    requested = categories or tuple(CATEGORY_PATTERNS.keys())
    started = datetime.now()
    base_url = base_url.rstrip("/")
    domain = domain_slug(base_url)
    run_stamp = started.strftime("%Y-%m-%dT%H%M")
    # One folder per domain — stable across re-crawls. History is tracked
    # via ``crawl-history.jsonl``; provenance bodies are bucketed by
    # ``run_stamp`` under ``provenance/``.
    run_dir = out_dir / domain
    run_dir.mkdir(parents=True, exist_ok=True)

    result = FocusedCrawlResult(base_url=base_url, output_dir=run_dir, status="pending")
    provenance: dict = {}

    try:
        # Fetch and save robots.txt + llms(.full).txt + sitemap.xml for
        # every site — small bodies, high provenance value. Raw HTML per
        # page is only saved when ``keep_raw`` is True.
        provenance_stamp_dir = run_dir / "provenance" / run_stamp
        # The bootstrap helpers below (provenance fetch, candidate discovery,
        # HEAD probe) all use sync httpx. Wrap each in asyncio.to_thread so
        # the event loop stays free — otherwise asyncio.wait_for(site_timeout)
        # in the caller can't fire and a slow domain blocks the slot forever.
        provenance = await asyncio.to_thread(
            _save_provenance, base_url, provenance_stamp_dir
        )

        per_category, had_sitemap = await asyncio.to_thread(
            select_candidate_urls, base_url
        )
        result.had_sitemap = had_sitemap

        # Trim to requested categories — but always keep homepage.
        kept = set(requested) | {HOMEPAGE_CATEGORY}
        per_category = {
            cat: urls for cat, urls in per_category.items() if cat in kept
        }

        if probe_live:
            per_category = await asyncio.to_thread(_probe_and_trim, per_category)

        url_to_category: dict[str, str] = {}
        for cat, urls in per_category.items():
            for u in urls:
                url_to_category.setdefault(u, cat)

        if not url_to_category:
            result.status = "no_pages"
            result.duration_s = (datetime.now() - started).total_seconds()
            return result

        logger.info(
            "focused site=%s total_candidates=%d per_category=%s",
            base_url, len(url_to_category),
            {k: len(v) for k, v in per_category.items()},
        )

        browser_cfg = BrowserConfig(
            headless=True,
            verbose=True,
            extra_args=["--disable-gpu", "--disable-dev-shm-usage", "--no-sandbox"],
        )
        run_cfg = CrawlerRunConfig(
            exclude_external_links=True,
            wait_until="domcontentloaded",
            page_timeout=timeout * 1000,
            word_count_threshold=1,
            cache_mode=CacheMode.BYPASS,
            stream=False,
            markdown_generator=DefaultMarkdownGenerator(content_filter=None),
        )
        dispatcher = MemoryAdaptiveDispatcher(
            memory_threshold_percent=memory_threshold_percent,
            check_interval=1.0,
            max_session_permit=max(1, int(max_concurrent)),
        )

        feeds_seen: set[str] = set()

        def _handle_page_result(page_result):
            url = getattr(page_result, "url", "")
            cat = url_to_category.get(urldefrag(url)[0]) or classify(url)
            if not cat:
                return
            if not getattr(page_result, "success", False):
                result.pages_failed += 1
                return

            category_dir = _category_subfolder_dir(run_dir, cat)
            try:
                raw_md, _nav, nbytes = _persist_page(
                    page_result,
                    base_url=base_url,
                    run_dir=category_dir,
                    keep_images=keep_images,
                    organise=False,
                    nav_collected=None,
                    nav_sections={},
                )
            except Exception as exc:
                logger.warning(
                    "persist failed for %s: %s",
                    getattr(page_result, "url", "?"), exc,
                )
                result.pages_failed += 1
                return
            if not raw_md:
                result.pages_failed += 1
                return

            # Save raw HTML alongside the .md for forever-auditable
            # provenance. crawl4ai exposes the fully-rendered HTML as
            # ``result.html``; fall back to ``cleaned_html`` if absent.
            # Sibling file (not parallel tree) so diff/audit is trivial.
            if keep_raw:
                raw_body = (
                    getattr(page_result, "html", None)
                    or getattr(page_result, "cleaned_html", None)
                )
                if raw_body:
                    html_name = (
                        "index.html"
                        if cat == HOMEPAGE_CATEGORY
                        else f"{url_to_filename(url)}.html"
                    )
                    try:
                        (category_dir / html_name).write_text(
                            raw_body if isinstance(raw_body, str)
                            else raw_body.decode("utf-8", "replace"),
                            encoding="utf-8",
                        )
                    except Exception as exc:
                        logger.debug("raw html write failed: %s", exc)

            result.pages_crawled += 1
            result.bytes_written += nbytes
            result.categories[cat] = result.categories.get(cat, 0) + 1

            links = getattr(page_result, "links", None) or {}
            for bucket in ("internal", "external"):
                for link in links.get(bucket, []) if isinstance(links, dict) else []:
                    href = link.get("href") if isinstance(link, dict) else None
                    if not href:
                        continue
                    low = href.lower()
                    if any(h in low for h in (
                        "youtube.com/", "youtu.be/",
                        "podbean.com", "buzzsprout.com", "subsplash.com",
                        "anchor.fm", "acast.com", "simplecast.com",
                        "libsyn.com", "transistor.fm", "spotify.com/show",
                        "podcasts.apple.com", "feeds.",
                        "/feed", "/rss", "podcast.xml",
                    )):
                        feeds_seen.add(href)

        # Crawl homepage first so its markdown is always written (and gets
        # first dibs at any nav-derived links); then the category pages in
        # parallel. Two sequential ``arun_many`` calls keep the dispatcher
        # semantics clean.
        homepage_urls = per_category.get(HOMEPAGE_CATEGORY, []) or []
        other_urls = sorted(
            u for u in url_to_category
            if url_to_category[u] != HOMEPAGE_CATEGORY
        )

        async with AsyncWebCrawler(config=browser_cfg) as crawler:
            if homepage_urls:
                first = await crawler.arun_many(
                    urls=homepage_urls, config=run_cfg, dispatcher=dispatcher,
                )
                for pr in first:
                    _handle_page_result(pr)

            if other_urls:
                rest = await crawler.arun_many(
                    urls=other_urls, config=run_cfg, dispatcher=dispatcher,
                )
                for pr in rest:
                    _handle_page_result(pr)

        result.feeds_found = sorted(feeds_seen)

        if result.pages_crawled == 0:
            result.status = "no_pages"
        elif result.pages_failed > 0:
            result.status = "partial"
        else:
            result.status = "success"

    except Exception as exc:
        if result.pages_crawled > 0:
            result.status = "partial"
        else:
            result.status = "error"
        result.error = f"{type(exc).__name__}: {exc}"
        logger.exception("crawl_site_focused crashed for %s", base_url)

    # Two JSON artifacts per run:
    #   - ``crawl.json`` — the latest run (overwrite-on-rerun)
    #   - ``crawl-history.jsonl`` — one line per run (append-only)
    # Both share the same schema so future re-crawls are diffable.
    run_record = {
        "base_url": base_url,
        "domain": domain,
        "run_stamp": run_stamp,
        "status": result.status,
        "pages_crawled": result.pages_crawled,
        "pages_failed": result.pages_failed,
        "bytes_written": result.bytes_written,
        "had_sitemap": result.had_sitemap,
        "categories": result.categories,
        "feeds_found": result.feeds_found,
        "provenance": provenance,
        "keep_raw": keep_raw,
        "duration_s": (datetime.now() - started).total_seconds(),
        "started_at": started.isoformat(timespec="seconds"),
    }
    try:
        (run_dir / "crawl.json").write_text(
            json.dumps(run_record, indent=2), encoding="utf-8",
        )
    except Exception:
        pass
    try:
        with (run_dir / "crawl-history.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(run_record) + "\n")
    except Exception:
        pass

    result.duration_s = (datetime.now() - started).total_seconds()
    return result
