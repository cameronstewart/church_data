"""Crawl one website via llms.txt / sitemap / link discovery into clean Markdown.

Ported from ~/.claude/scripts/crawl4ai-site.py and since extended to match the
crawl4AI reference examples (coleam00/ottomator-agents). Key patterns:

- Seed discovery preference order: ``llms-full.txt`` > ``llms.txt`` >
  ``robots.txt`` ``Sitemap:`` > well-known ``sitemap.xml`` paths > link
  discovery from the homepage.
- Wave-based crawl using ``crawler.arun_many`` + ``MemoryAdaptiveDispatcher``
  so each wave of URLs is fetched in parallel under a memory cap rather than
  serially.
- Internal-link extraction via crawl4ai's ``result.links["internal"]`` with
  a markdown-regex fallback.
- URL normalisation via ``urldefrag`` so query strings (pagination) survive
  but ``#fragment`` doesn't cause revisits.

The crawl4ai / patchright imports are local to ``crawl_site`` so importing
this module does not require the ``[crawl]`` extra — only running it does.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urldefrag, urljoin, urlparse

import httpx

from ..discovery import sitemap as sitemap_mod

logger = logging.getLogger(__name__)


_LLMS_TXT_PATHS: tuple[str, ...] = ("/llms-full.txt", "/llms.txt")


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


@dataclass
class CrawlResult:
    """Outcome of a single-site crawl."""

    base_url: str
    output_dir: Optional[Path] = None
    status: str = "pending"
    # status: success | partial | no_pages | error
    pages_crawled: int = 0
    pages_failed: int = 0
    bytes_written: int = 0
    had_sitemap: bool = False
    duration_s: float = 0.0
    error: Optional[str] = None
    nav_sections: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Sitemap discovery
# ---------------------------------------------------------------------------


def _fetch_llms_txt(
    base_url: str, *, http_timeout: float = 20.0
) -> tuple[Optional[str], list[str]]:
    """Try ``/llms-full.txt`` then ``/llms.txt`` and extract absolute URLs.

    Returns ``(source_path, urls)``: the path that hit (or ``None`` if
    neither exists), and a deduplicated list of absolute URLs parsed from
    the body (Markdown-style ``[text](url)`` links plus bare ``http(s)://``
    substrings). Failures are silent — the caller falls back to sitemap.
    """
    origin = base_url.rstrip("/")
    link_re = re.compile(r"\[[^\]]*\]\((https?://[^)]+)\)")
    bare_re = re.compile(r"(?<![\w@/])(https?://[^\s)>\]]+)")

    for path in _LLMS_TXT_PATHS:
        url = origin + path
        try:
            resp = httpx.get(url, follow_redirects=True, timeout=http_timeout)
        except Exception as exc:
            logger.debug("llms.txt fetch failed %s: %s", url, exc)
            continue
        if resp.status_code >= 400:
            continue
        ctype = resp.headers.get("content-type", "").lower()
        body = resp.text or ""
        # Avoid serving an HTML 404 page as "llms.txt". Require text/plain
        # or text/markdown, or at least no <html> in the body.
        if "html" in ctype or "<html" in body[:500].lower():
            continue
        if not body.strip():
            continue

        found: list[str] = [m.group(1) for m in link_re.finditer(body)]
        # Extend with bare URLs (the Pydantic AI llms-full.txt lists them
        # inline). Keep same-host to avoid crawling external references.
        base_host = (urlparse(base_url).hostname or "").lower()
        for m in bare_re.finditer(body):
            host = (urlparse(m.group(1)).hostname or "").lower()
            if host == base_host:
                found.append(m.group(1))

        seen: set[str] = set()
        unique: list[str] = []
        for u in found:
            if u not in seen:
                seen.add(u)
                unique.append(u)
        if unique:
            logger.info(
                "llms.txt seeded %d urls from %s", len(unique), url
            )
            return path, unique
    return None, []


def discover_seed_urls(
    base_url: str, *, http_timeout: float = 20.0
) -> tuple[list[str], str]:
    """Return ``(seed_urls, source)`` for a site.

    Source string is one of ``"llms-full.txt"``, ``"llms.txt"``,
    ``"sitemap"``, or ``"link-discovery"``. An empty ``seed_urls`` list
    plus ``"link-discovery"`` tells the caller to begin from the homepage
    and walk internal links.
    """
    llms_source, llms_urls = _fetch_llms_txt(base_url, http_timeout=http_timeout)
    if llms_urls:
        return llms_urls, llms_source.lstrip("/")

    with httpx.Client(
        timeout=http_timeout, follow_redirects=True, headers={
            "User-Agent": "church-data/0.1 (+https://github.com/)",
        },
    ) as client:
        sitemaps = sitemap_mod.discover_sitemaps(base_url, client=client)
        seen: set[str] = set()
        urls: list[str] = []
        for sm_url in sitemaps:
            try:
                page_urls = sitemap_mod.fetch_sitemap_urls(sm_url, client=client)
            except Exception as exc:
                logger.debug("sitemap fetch failed %s: %s", sm_url, exc)
                continue
            for u in page_urls:
                if u not in seen:
                    seen.add(u)
                    urls.append(u)
            if urls:
                break  # first sitemap with content is usually enough
        if urls:
            return urls, "sitemap"

    return [], "link-discovery"


# Backwards-compatibility shim. Callers elsewhere may still import the old
# name; delegate to the richer discovery path.
def fetch_sitemap_urls(base_url: str, *, http_timeout: float = 30.0) -> list[str]:
    urls, _source = discover_seed_urls(base_url, http_timeout=http_timeout)
    return urls


# ---------------------------------------------------------------------------
# Link discovery (sitemap fallback)
# ---------------------------------------------------------------------------

INTERNAL_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)]+)\)")


# URL-path fragments that explode into hundreds of sub-pages without
# carrying sermon/feed value. Rejecting them keeps crawl budget on pages
# that actually tell us about the church. Matched case-insensitively as
# substrings of ``parsed.path``.
_DEAD_END_PATH_PATTERNS: tuple[str, ...] = (
    "/whats-on-cal", "/calendar", "/events/", "/event-", "/event/",
    "/tribe-events", "/my-calendar",
    "/tag/", "/author/", "/category/",
    "/cart", "/checkout", "/account", "/login", "/register",
    "/?add-to-cart", "/?s=",
)


def extract_internal_links(md: str, base_url: str) -> set[str]:
    """Return normalised same-domain URLs linked from markdown content."""
    parsed_base = urlparse(base_url)
    base_host = parsed_base.hostname or ""
    skip_exts = {
        ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".avif",
        ".ico", ".pdf", ".zip", ".xml", ".json", ".txt", ".rss",
        ".css", ".js", ".woff", ".woff2", ".ttf", ".eot",
    }

    found: set[str] = set()
    for _text, href in INTERNAL_LINK_RE.findall(md):
        href = href.strip()
        parsed = urlparse(href)
        if parsed.hostname and parsed.hostname != base_host:
            continue
        path = parsed.path.rstrip("/")
        if any(path.lower().endswith(ext) for ext in skip_exts):
            continue
        if href.startswith("data:") or href.startswith("#"):
            continue
        low_full = (parsed.path + ("?" + parsed.query if parsed.query else "")).lower()
        if any(pat in low_full for pat in _DEAD_END_PATH_PATTERNS):
            continue
        clean = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if not clean.endswith("/"):
            clean += "/"
        found.add(clean)
    return found


# ---------------------------------------------------------------------------
# Markdown helpers
# ---------------------------------------------------------------------------

IMAGE_RE = re.compile(
    r"!\[[^\]]*\]\([^)]*\.(png|jpg|jpeg|gif|svg|webp|avif|ico)[^)]*\)",
    re.IGNORECASE,
)
EMPTY_HEADING_RE = re.compile(r"^#{1,6}\s*$", re.MULTILINE)
MULTI_BLANK_RE = re.compile(r"\n{3,}")

CTA_NOISE = frozenset(
    {
        "schedule a demo",
        "book a demo",
        "get started",
        "request a demo",
        "start free trial",
        "try for free",
    }
)


def clean_markdown(md: str, *, keep_images: bool = True) -> str:
    """Strip boilerplate and tidy whitespace.

    When keep_images is False the markdown image references are removed
    along with any headings that end up empty as a result.
    """
    if not keep_images:
        md = IMAGE_RE.sub("", md)
        md = EMPTY_HEADING_RE.sub("", md)

    out_lines: list[str] = []
    for line in md.splitlines():
        low = line.strip().lower()
        if "cookie" in low and ("accept" in low or "consent" in low):
            continue
        if low in CTA_NOISE:
            continue
        out_lines.append(line)

    text = "\n".join(out_lines)
    text = MULTI_BLANK_RE.sub("\n\n", text)
    return text.strip() + "\n"


def split_nav_and_content(md: str) -> tuple[str, str]:
    """Split the leading navigation block from page content."""
    lines = md.splitlines()

    for i, line in enumerate(lines):
        if line.startswith("# ") and i > 0:
            nav = "\n".join(lines[:i]).strip()
            content = "\n".join(lines[i:]).strip() + "\n"
            return nav, content

    for i, line in enumerate(lines):
        if line.startswith("## ") and i > 3:
            nav = "\n".join(lines[:i]).strip()
            content = "\n".join(lines[i:]).strip() + "\n"
            return nav, content

    return "", md


def _markdown_text(result) -> str:
    """Extract raw markdown string from a crawl4ai result.

    Always prefers raw_markdown over fit_markdown so navigation links
    survive for later link discovery.
    """
    md = result.markdown
    if md is None:
        return ""
    if isinstance(md, str):
        return md
    if hasattr(md, "raw_markdown") and md.raw_markdown:
        return md.raw_markdown
    if hasattr(md, "fit_markdown") and md.fit_markdown:
        return md.fit_markdown
    return str(md)


# ---------------------------------------------------------------------------
# File naming
# ---------------------------------------------------------------------------


def url_to_filename(url: str) -> str:
    """Turn a URL into a safe Markdown filename stem.

    Apex URL (``/``) and ``/index.html`` both resolve to ``index`` — the
    canonical "homepage document" name shared with static-site tooling
    and with our ``keep_raw`` sibling ``index.html`` files.
    """
    parsed = urlparse(url)
    path = parsed.path.strip("/")
    if not path:
        return "index"
    name = path.replace("/", "-")
    return re.sub(r"\.html?$", "", name)


def url_to_subfolder(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path.strip("/")
    if not path or "/" not in path:
        return ""
    return path.split("/")[0]


# ---------------------------------------------------------------------------
# Navigation section parsing
# ---------------------------------------------------------------------------

LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
HEADING_RE = re.compile(r"^#{1,6}\s+(.+)")
BOLD_RE = re.compile(r"^\*\*(.+?)\*\*")


def _resolve_href(href: str, base_origin: str) -> Optional[str]:
    href = href.strip()
    if href.startswith("#") or href.startswith("mailto:") or href.startswith("tel:"):
        return None
    if href.startswith("/"):
        return base_origin + href.split("#")[0].split("?")[0].rstrip("/")
    if href.startswith("http"):
        parsed = urlparse(href)
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
    return base_origin + "/" + href.split("#")[0].split("?")[0].rstrip("/")


def section_to_foldername(section: str) -> str:
    name = section.lower().strip()
    name = re.sub(r"[^\w\s-]", "", name)
    name = re.sub(r"[\s_]+", "-", name)
    name = name.strip("-")
    return name or "other"


def parse_nav_sections(nav_md: str, base_url: str) -> dict[str, str]:
    """Map URL -> navigation-section display name, for subfolder grouping."""
    parsed_base = urlparse(base_url)
    base_origin = f"{parsed_base.scheme}://{parsed_base.netloc}"

    url_to_section: dict[str, str] = {}
    current_section = ""

    lines = nav_md.splitlines()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue

        links = LINK_RE.findall(stripped)
        is_header = False
        header_text = ""

        m = HEADING_RE.match(stripped)
        if m:
            header_text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", m.group(1)).strip()
            is_header = True

        if not is_header:
            m = BOLD_RE.match(stripped)
            if m and not links:
                header_text = m.group(1).strip()
                is_header = True

        if not is_header and not links:
            clean = re.sub(r"[*_`#]", "", stripped).strip()
            if clean and len(clean) < 50:
                header_text = clean
                is_header = True

        if not is_header and len(links) == 1:
            text_without_link = LINK_RE.sub("", stripped).strip()
            if not text_without_link or text_without_link in ("-", "*", "\u2022"):
                current_indent = len(line) - len(line.lstrip())
                next_indent = None
                for j in range(i + 1, min(i + 3, len(lines))):
                    if lines[j].strip():
                        next_indent = len(lines[j]) - len(lines[j].lstrip())
                        break
                if next_indent is not None and next_indent > current_indent:
                    header_text = links[0][0].strip()
                    is_header = True
                    full_url = _resolve_href(links[0][1], base_origin)
                    if full_url:
                        url_to_section[full_url] = header_text

        if is_header:
            current_section = header_text
            continue

        if links and current_section:
            for _text, href in links:
                full_url = _resolve_href(href, base_origin)
                if full_url:
                    url_to_section[full_url] = current_section

    return url_to_section


# ---------------------------------------------------------------------------
# Core crawl loop
# ---------------------------------------------------------------------------


async def _crawl_one(
    crawler,
    url: str,
    run_cfg,
    base_url: str,
    out_dir: Path,
    *,
    keep_images: bool,
    organise: bool,
    nav_collected: Optional[str],
    nav_sections: dict[str, str],
) -> tuple[Optional[str], Optional[str], Optional[str], int]:
    """Crawl a single URL and write its markdown file.

    Returns (raw_md, nav_collected, error_or_none, bytes_written).
    """
    fname = url_to_filename(url)
    logger.info("crawling %s", url)

    try:
        result = await crawler.arun(url=url, config=run_cfg)
        if not result.success:
            err = getattr(result, "error_message", "unknown error")
            return None, nav_collected, f"FAILED: {err}", 0

        md = _markdown_text(result)
        md = clean_markdown(md, keep_images=keep_images)
        nav, content = split_nav_and_content(md)

        if nav_collected is None and nav:
            nav_collected = nav
            if organise:
                nav_sections.update(parse_nav_sections(nav, base_url))

        if organise:
            normalised_url = url.split("#")[0].split("?")[0].rstrip("/")
            if normalised_url in nav_sections:
                subfolder = section_to_foldername(nav_sections[normalised_url])
            else:
                subfolder = url_to_subfolder(url)
            target_dir = (out_dir / subfolder) if subfolder else out_dir
        else:
            target_dir = out_dir

        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / f"{fname}.md"
        payload = content.encode("utf-8")
        out_path.write_bytes(payload)
        return md, nav_collected, None, len(payload)

    except Exception as exc:
        return None, nav_collected, f"ERROR: {exc}", 0


def _normalise_crawl_url(url: str) -> str:
    """Drop ``#fragment`` but keep query string. Pagination (`?page=2`) stays
    distinct from the un-paginated root — without this, crawl4ai examples 5's
    link collection would collapse paginated content onto the first page."""
    return urldefrag(url)[0]


def _links_from_crawl_result(result_obj, base_url: str) -> set[str]:
    """Pull same-host internal links from a crawl4ai page result.

    Prefers crawl4ai's own ``result.links["internal"]`` because it parses
    the live DOM (links may be JS-injected and absent from the markdown
    output). Falls back to our markdown regex if ``result.links`` isn't
    populated.
    """
    out: set[str] = set()
    base_host = (urlparse(base_url).hostname or "").lower()

    links = getattr(result_obj, "links", None) or {}
    internal = links.get("internal", []) if isinstance(links, dict) else []
    for link in internal:
        href = link.get("href") if isinstance(link, dict) else None
        if not href:
            continue
        href = _normalise_crawl_url(href)
        parsed = urlparse(href)
        if parsed.hostname and parsed.hostname.lower() != base_host:
            continue
        path = parsed.path or "/"
        low_full = (path + ("?" + parsed.query if parsed.query else "")).lower()
        if any(pat in low_full for pat in _DEAD_END_PATH_PATTERNS):
            continue
        out.add(href)

    if not out:
        md = _markdown_text(result_obj) or ""
        for u in extract_internal_links(md, base_url):
            out.add(_normalise_crawl_url(u))

    return out


def _persist_page(
    crawl_result,
    *,
    base_url: str,
    run_dir: Path,
    keep_images: bool,
    organise: bool,
    nav_collected: Optional[str],
    nav_sections: dict[str, str],
) -> tuple[Optional[str], Optional[str], int]:
    """Clean + write the markdown for one crawl4ai page result.

    Returns ``(raw_md, nav_collected, bytes_written)``. Pure (no network).
    """
    url = getattr(crawl_result, "url", "")
    md = _markdown_text(crawl_result)
    md = clean_markdown(md, keep_images=keep_images)
    nav, content = split_nav_and_content(md)

    if nav_collected is None and nav:
        nav_collected = nav
        if organise:
            nav_sections.update(parse_nav_sections(nav, base_url))

    if organise:
        normalised_url = _normalise_crawl_url(url).rstrip("/")
        if normalised_url in nav_sections:
            subfolder = section_to_foldername(nav_sections[normalised_url])
        else:
            subfolder = url_to_subfolder(url)
        target_dir = (run_dir / subfolder) if subfolder else run_dir
    else:
        target_dir = run_dir

    target_dir.mkdir(parents=True, exist_ok=True)
    fname = url_to_filename(url)
    out_path = target_dir / f"{fname}.md"
    payload = content.encode("utf-8")
    out_path.write_bytes(payload)
    return md, nav_collected, len(payload)


async def crawl_site(
    base_url: str,
    out_dir: Path,
    *,
    keep_images: bool = True,
    organise: bool = True,
    timeout: int = 60,
    depth: int = 2,
    max_concurrent: int = 5,
    memory_threshold_percent: float = 70.0,
    wave_batch_size: int = 100,
    max_total_urls: int = 500,
) -> CrawlResult:
    """Crawl all pages of a site into clean Markdown.

    Seed URL discovery tries ``llms-full.txt`` / ``llms.txt`` first, then
    the richer ``discovery.sitemap`` path (robots.txt + well-known paths
    + sitemap-index recursion + gzip), then finally link discovery from
    the homepage walking up to ``depth`` waves.

    Each wave is fetched in parallel via crawl4ai's ``arun_many`` +
    ``MemoryAdaptiveDispatcher`` — the dispatcher throttles on memory
    (``memory_threshold_percent``) so large sites don't OOM the host.
    """
    from crawl4ai import (
        AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig,
        MemoryAdaptiveDispatcher,
    )
    from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator

    started = datetime.now()
    base_url = base_url.rstrip("/")
    parsed_base = urlparse(base_url)
    host = (parsed_base.hostname or "site").lower()
    if host.startswith("www."):
        host = host[4:]
    domain = host
    # One folder per domain — stable across re-crawls. Shared naming
    # convention with ``crawl_site_focused``: crawl.json for the latest
    # run summary, crawl-history.jsonl as the append-only log.
    run_stamp = started.strftime("%Y-%m-%dT%H%M")
    run_dir = out_dir / domain
    run_dir.mkdir(parents=True, exist_ok=True)

    result = CrawlResult(base_url=base_url, output_dir=run_dir, status="pending")

    try:
        seed_urls, seed_source = discover_seed_urls(base_url)
        use_link_discovery = not seed_urls
        result.had_sitemap = not use_link_discovery

        if use_link_discovery:
            seed_urls = [base_url + "/"]
        else:
            seed_urls = [
                u
                for u in seed_urls
                if not any(u.endswith(ext) for ext in (".xml", ".json", ".txt", ".rss"))
                and not any(pat in u.lower() for pat in _DEAD_END_PATH_PATTERNS)
            ]

        logger.info(
            "site=%s source=%s seed_pages=%d",
            base_url,
            seed_source,
            len(seed_urls),
        )

        # Stability flags for WSL/Docker environments (examples 2 & 3 from
        # the crawl4AI reference repo). ``verbose=False`` silences crawl4ai's
        # default per-URL prints which double the log volume.
        browser_cfg = BrowserConfig(
            headless=True,
            verbose=False,
            extra_args=["--disable-gpu", "--disable-dev-shm-usage", "--no-sandbox"],
        )
        # ``CacheMode.BYPASS`` is the reference-example default for batch
        # crawls; avoids stale hits on sites we re-crawl via ``--stale-days``.
        # Content filter is explicitly None so themed WP sites don't get
        # their sermon bodies stripped.
        #
        # ``wait_until="domcontentloaded"`` instead of ``"networkidle"``:
        # image-heavy Squarespace / Wix sites never reach networkidle
        # before the Chromium target closes, which kills the entire
        # arun_many batch. domcontentloaded returns as soon as HTML + inline
        # scripts have parsed — enough for markdown extraction, and it's
        # what crawl4ai recommends for bulk crawls.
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

        nav_collected: Optional[str] = None
        nav_sections: dict[str, str] = {}
        crawled_urls: set[str] = set()

        async with AsyncWebCrawler(config=browser_cfg) as crawler:
            current_wave = [_normalise_crawl_url(u) for u in seed_urls]
            # Cap the total URLs the crawler will ever attempt so a sitemap
            # with thousands of entries doesn't exhaust memory. ``arun_many``
            # blew up on inchurch.com.au (2,421 seed URLs → every page failed
            # with empty error messages) before this cap was added.
            if max_total_urls > 0:
                current_wave = current_wave[:max_total_urls]
            wave = 0
            max_waves = depth if use_link_discovery else 0

            while current_wave:
                # De-dup against already-crawled URLs before firing the batch.
                new_urls = [u for u in current_wave if u not in crawled_urls]
                if not new_urls:
                    break

                next_wave_links: set[str] = set()

                # Chunk the wave into batches so the dispatcher's memory gate
                # actually gets a chance to pause between chunks. Without
                # chunking, crawl4ai queues every URL at once and Chromium
                # OOMs on large sitemaps.
                wave_batch = max(1, int(wave_batch_size))
                for start in range(0, len(new_urls), wave_batch):
                    batch = new_urls[start : start + wave_batch]
                    for u in batch:
                        crawled_urls.add(u)

                    logger.info(
                        "site=%s wave=%d chunk=%d/%d urls=%d concurrency<=%d",
                        base_url, wave,
                        start // wave_batch + 1,
                        (len(new_urls) + wave_batch - 1) // wave_batch,
                        len(batch), max_concurrent,
                    )

                    try:
                        chunk_results = await crawler.arun_many(
                            urls=batch, config=run_cfg, dispatcher=dispatcher,
                        )
                    except Exception as exc:
                        logger.warning(
                            "arun_many failed for site=%s wave=%d chunk@%d: %s",
                            base_url, wave, start, exc,
                        )
                        chunk_results = []
                    wave_results = chunk_results

                    for page_result in wave_results:
                        if not getattr(page_result, "success", False):
                            result.pages_failed += 1
                            continue
                        try:
                            raw_md, nav_collected, nbytes = _persist_page(
                                page_result,
                                base_url=base_url,
                                run_dir=run_dir,
                                keep_images=keep_images,
                                organise=organise,
                                nav_collected=nav_collected,
                                nav_sections=nav_sections,
                            )
                        except Exception as exc:
                            logger.warning(
                                "persist failed for %s: %s",
                                getattr(page_result, "url", "?"), exc,
                            )
                            result.pages_failed += 1
                            continue
                        if not raw_md:
                            result.pages_failed += 1
                            continue
                        result.pages_crawled += 1
                        result.bytes_written += nbytes
                        if use_link_discovery and wave < max_waves:
                            next_wave_links.update(
                                _links_from_crawl_result(page_result, base_url)
                            )

                if use_link_discovery and wave < max_waves:
                    current_wave = sorted(next_wave_links - crawled_urls)
                    wave += 1
                else:
                    current_wave = []

        if nav_collected:
            site_name = parsed_base.hostname or "Site"
            (run_dir / "_navigation.md").write_text(
                f"# {site_name} — Site Navigation\n\n{nav_collected}\n",
                encoding="utf-8",
            )
            result.nav_sections = sorted(set(nav_sections.values()))

        if result.pages_crawled == 0:
            result.status = "no_pages"
        elif result.pages_failed > 0:
            result.status = "partial"
        else:
            result.status = "success"

    except Exception as exc:
        # Preserve any pages already written — a crash during browser
        # shutdown, a Chromium target-closed mid-sitemap, or a page-level
        # cancellation must not overwrite a run that produced real output
        # with a status of 'error'.
        if result.pages_crawled > 0:
            result.status = "partial"
        else:
            result.status = "error"
        result.error = f"{type(exc).__name__}: {exc}"
        logger.exception("crawl_site crashed for %s", base_url)

    result.duration_s = (datetime.now() - started).total_seconds()
    return result
