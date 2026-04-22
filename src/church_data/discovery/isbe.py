"""Load the 1915 International Standard Bible Encyclopedia (ISBE).

Source: https://www.internationalstandardbible.com/ hosts the full 1915
edition as clean per-entry HTML pages, public domain. Each letter A-Z
has an index at ``/<letter>/index.html`` listing entry links of the
form ``/<letter>/<topic-slug>.html``.

This module provides:

1. An HTML-to-entries parser (``parse_html_entries``) that extracts one
   headword + article body per page (and also handles multi-entry pages
   with <h1>/<h2>/<h3> headings for fixture/test cases).
2. A JSON cache format (``data/isbe/isbe_1915.json``) keyed by headword
   with ``body`` and parsed scripture ``refs``.
3. A SQLite loader that ingests entries + refs idempotently into
   ``isbe_entries`` and ``isbe_entry_refs``.
4. A polite fetcher (resume-aware) that walks the 26 letter indexes
   and saves each entry's HTML to a cache directory.

Usage paths
-----------

- ``--path PATH.json``: load from a pre-built JSON cache (fast path, no
  network). This is the path exercised by tests.
- ``--path CACHE_DIR``: load from a directory of per-entry HTML files
  (the output of ``fetch_entries()``).
- ``--path PATH.html``: load a single HTML page (useful for fixtures).
- No ``--path``: live fetch into ``data/isbe/html/`` and then parse.

Reference extraction
--------------------

Scripture citations inside an article body are extracted via the
existing ``extract.bible`` parser which already handles ISBE-style
abbreviations (``Mt``, ``Mk``, ``Lk``, ``Jn``, ``Prov.`` etc.).
Per-article references are deduplicated before writing so re-runs
converge.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Optional
from urllib.parse import urljoin

from ..extract import bible as bible_extract

logger = logging.getLogger(__name__)

ISBE_BASE = "https://www.internationalstandardbible.com"
ISBE_LETTERS = tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZ")

# Entry links on a letter index page look like
#   <a href="topic-name.html">TOPIC NAME</a>
# (relative, no leading slash). Some indexes use absolute paths like
#   <a href="/A/topic-name.html">TOPIC NAME</a>
# We accept both. index.html and the letter landing page itself are
# filtered out.
_ENTRY_LINK_RE = re.compile(
    r'href="(?P<href>(?:/[A-Z]/)?[a-z0-9][a-z0-9\-]*\.html)"',
    re.IGNORECASE,
)

# In CCEL ISBE, each entry begins with a <h1> or <h2> (or bold <b>) of
# the headword, followed by body text until the next heading. We use
# BeautifulSoup for robustness; the regex is only used for URL discovery.


@dataclass
class IsbeImportStats:
    entries_read: int = 0
    entries_written: int = 0
    refs_written: int = 0
    entries_skipped_duplicate: int = 0
    entries_skipped_empty: int = 0


@dataclass
class IsbeEntry:
    headword: str
    body: str
    refs: list[tuple[str, int, Optional[int], Optional[int], str]] = field(
        default_factory=list
    )


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _slugify(headword: str) -> str:
    s = headword.strip().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-") or "entry"


def _refs_for_body(body: str) -> list[tuple[str, int, Optional[int], Optional[int], str]]:
    refs = bible_extract.extract(body)
    seen: set[tuple] = set()
    out: list[tuple[str, int, Optional[int], Optional[int], str]] = []
    for ref in refs:
        key = (ref.book, ref.chapter, ref.verse_start, ref.verse_end)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            (ref.book, ref.chapter, ref.verse_start, ref.verse_end, ref.reference_text)
        )
    return out


def parse_html_entries(html: str) -> list[IsbeEntry]:
    """Parse an ISBE HTML page into a list of entries.

    Two modes:

    * **Single-entry pages** (as served by internationalstandardbible.com):
      the whole page is one article. Headword = first <h1>/<h2>/<h3> or
      <title> tag; body = cleaned text of the main content.
    * **Multi-entry pages** (used by test fixtures): any page with
      multiple <h1>/<h2>/<h3> tags is treated as a sequence of entries,
      each running from its heading until the next heading.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    entries: list[IsbeEntry] = []

    h1_tags = soup.find_all("h1")
    other_headings = soup.find_all(["h2", "h3"])

    # Single-entry path: exactly one <h1> (real ISBE entry pages). The h1
    # is the headword; the whole article body (minus nav/footer) is the
    # entry text. Internal <h2>/<h3> subsections ("1. Family:", etc.) are
    # preserved inline as part of the body.
    if len(h1_tags) == 1:
        headword = h1_tags[0].get_text(" ", strip=True)
        if not headword or len(headword) > 200:
            return entries
        # Prefer the <div id="content"> when present (strips site chrome
        # like nav, sidebars, ads). Fall back to <body>.
        content = soup.find(id="content") or soup.body or soup
        for junk in content.find_all(
            ["script", "style", "nav", "header", "footer", "aside"]
        ):
            junk.extract()
        body = re.sub(r"\s+", " ", content.get_text(" ", strip=True)).strip()
        # Strip the headword itself off the front if it was included.
        if body.startswith(headword):
            body = body[len(headword):].strip()
        if not body:
            return entries
        entries.append(
            IsbeEntry(
                headword=headword,
                body=body,
                refs=_refs_for_body(body),
            )
        )
        return entries

    # Multi-entry path (fixtures / legacy pages): treat each h1/h2/h3 as
    # its own entry section.
    all_headings = soup.find_all(["h1", "h2", "h3"])
    for heading in all_headings:
        headword = heading.get_text(" ", strip=True)
        if not headword or len(headword) > 120:
            continue
        body_parts: list[str] = []
        for sib in heading.next_siblings:
            if getattr(sib, "name", None) in {"h1", "h2", "h3"}:
                break
            text = (
                sib.get_text(" ", strip=True)
                if hasattr(sib, "get_text") else str(sib)
            )
            if text:
                body_parts.append(text)
        body = re.sub(r"\s+", " ", " ".join(body_parts)).strip()
        if not body:
            continue
        entries.append(
            IsbeEntry(
                headword=headword,
                body=body,
                refs=_refs_for_body(body),
            )
        )
    return entries


def parse_entries_from_dir(html_dir: Path) -> Iterator[IsbeEntry]:
    """Yield entries parsed out of every ``*.html`` file in ``html_dir``."""
    for html_file in sorted(html_dir.rglob("*.html")):
        try:
            text = html_file.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            logger.warning("Failed to read %s: %s", html_file, exc)
            continue
        for entry in parse_html_entries(text):
            yield entry


def load_json_cache(path: Path) -> list[IsbeEntry]:
    """Read a pre-built ``isbe_1915.json`` file into entry objects."""
    data = json.loads(path.read_text(encoding="utf-8"))
    entries: list[IsbeEntry] = []
    for headword, payload in data.items():
        body = payload.get("body", "") if isinstance(payload, dict) else ""
        raw_refs = payload.get("refs", []) if isinstance(payload, dict) else []
        refs: list[tuple[str, int, Optional[int], Optional[int], str]] = []
        for r in raw_refs:
            # Two shapes accepted: 4-tuple (book, chap, vs, ve) or
            # 5-tuple (book, chap, vs, ve, text). Missing text is
            # reconstructed from the components.
            if not isinstance(r, (list, tuple)) or len(r) < 2:
                continue
            book = r[0]
            try:
                chapter = int(r[1])
            except (TypeError, ValueError):
                continue
            vs = r[2] if len(r) > 2 else None
            ve = r[3] if len(r) > 3 else None
            vs = int(vs) if vs not in (None, "") else None
            ve = int(ve) if ve not in (None, "") else None
            text = r[4] if len(r) > 4 else None
            if not text:
                if vs is None:
                    text = f"{book} {chapter}"
                elif ve is None or ve == vs:
                    text = f"{book} {chapter}:{vs}"
                else:
                    text = f"{book} {chapter}:{vs}-{ve}"
            refs.append((book, chapter, vs, ve, text))
        entries.append(IsbeEntry(headword=headword, body=body, refs=refs))
    return entries


def save_json_cache(entries: Iterable[IsbeEntry], path: Path) -> int:
    """Persist entries to ``isbe_1915.json``. Returns the count written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, dict] = {}
    count = 0
    for entry in entries:
        payload[entry.headword] = {
            "body": entry.body,
            "refs": [list(r) for r in entry.refs],
        }
        count += 1
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=0), encoding="utf-8")
    return count


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------


def load_isbe(
    conn: sqlite3.Connection,
    entries: Iterable[IsbeEntry],
    *,
    dry_run: bool = False,
) -> IsbeImportStats:
    """Insert ISBE entries + refs into SQLite. Idempotent by headword."""
    stats = IsbeImportStats()
    cur = conn.cursor()

    entry_sql = (
        "INSERT INTO isbe_entries (headword, slug, body, source) "
        "VALUES (?, ?, ?, 'isbe-1915') "
        "ON CONFLICT(headword) DO UPDATE SET "
        "  slug = excluded.slug, "
        "  body = excluded.body, "
        "  loaded_at = datetime('now') "
        "RETURNING id"
    )
    ref_del_sql = "DELETE FROM isbe_entry_refs WHERE entry_id = ?"
    ref_sql = (
        "INSERT OR IGNORE INTO isbe_entry_refs "
        "(entry_id, book, chapter, verse_start, verse_end, reference_text) "
        "VALUES (?, ?, ?, ?, ?, ?)"
    )

    for entry in entries:
        stats.entries_read += 1
        if not entry.headword or not entry.body:
            stats.entries_skipped_empty += 1
            continue
        slug = _slugify(entry.headword)

        if dry_run:
            stats.entries_written += 1
            stats.refs_written += len(entry.refs)
            continue

        row = cur.execute(entry_sql, (entry.headword, slug, entry.body)).fetchone()
        entry_id = row[0] if row else None
        if entry_id is None:
            # RETURNING not supported? Fall back to lookup.
            lookup = cur.execute(
                "SELECT id FROM isbe_entries WHERE headword = ?", (entry.headword,)
            ).fetchone()
            entry_id = lookup[0] if lookup else None
        if entry_id is None:
            continue
        stats.entries_written += 1

        # Replace the ref set for this entry so re-runs converge.
        cur.execute(ref_del_sql, (entry_id,))
        for book, chapter, vs, ve, text in entry.refs:
            cur.execute(ref_sql, (entry_id, book, chapter, vs, ve, text))
            stats.refs_written += 1

    if not dry_run:
        conn.commit()
    return stats


# ---------------------------------------------------------------------------
# CCEL fetcher (resume-aware)
# ---------------------------------------------------------------------------


def _http_get(url: str, *, timeout: float = 30.0) -> str:
    import httpx

    headers = {
        "User-Agent": "church-data/0.1 (+https://github.com/cameronstewart/church_data)",
        "Accept": "text/html, */*",
    }
    resp = httpx.get(url, timeout=timeout, follow_redirects=True, headers=headers)
    resp.raise_for_status()
    return resp.text


def _discover_entry_urls(letter: str, index_html: str) -> list[str]:
    """Extract per-entry HTML paths from a letter index page."""
    urls: list[str] = []
    seen: set[str] = set()
    for match in _ENTRY_LINK_RE.finditer(index_html):
        href = match.group("href")
        # Normalise to absolute site path.
        if href.startswith("/"):
            path = href
        else:
            path = f"/{letter}/{href}"
        if path.lower().endswith("/index.html"):
            continue
        if path in seen:
            continue
        seen.add(path)
        urls.append(f"{ISBE_BASE}{path}")
    return urls


def fetch_entries(
    cache_dir: Path,
    *,
    base_url: str = ISBE_BASE,
    letters: tuple[str, ...] = ISBE_LETTERS,
    per_page_delay: float = 0.3,
    limit: Optional[int] = None,
) -> int:
    """Download ISBE entry pages from internationalstandardbible.com.

    Walks the 26 letter index pages, collects entry links, and fetches
    each into ``cache_dir/<letter>/<slug>.html``. Resume-aware: skips
    any file already on disk. Returns the count of entries written this
    run. ``limit`` caps the total number of entries fetched (useful for
    dev runs).
    """
    cache_dir.mkdir(parents=True, exist_ok=True)

    all_entry_urls: list[str] = []
    for letter in letters:
        index_url = f"{base_url}/{letter}/index.html"
        local_index = cache_dir / letter / "index.html"
        local_index.parent.mkdir(parents=True, exist_ok=True)
        if local_index.exists():
            index_html = local_index.read_text(encoding="utf-8")
        else:
            try:
                index_html = _http_get(index_url)
            except Exception as exc:
                logger.warning("Index fetch failed for %s: %s", letter, exc)
                continue
            local_index.write_text(index_html, encoding="utf-8")
            time.sleep(per_page_delay)
        all_entry_urls.extend(_discover_entry_urls(letter, index_html))

    if limit is not None:
        all_entry_urls = all_entry_urls[:limit]

    downloaded = 0
    for i, url in enumerate(all_entry_urls, 1):
        # URL path is /<letter>/<slug>.html; mirror that on disk.
        path_part = url[len(base_url):].lstrip("/")
        target = cache_dir / path_part
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            continue
        try:
            html = _http_get(url)
        except Exception as exc:
            logger.warning("Entry fetch failed for %s: %s", url, exc)
            continue
        target.write_text(html, encoding="utf-8")
        downloaded += 1
        if downloaded % 100 == 0:
            logger.info("Fetched %d/%d entries", downloaded, len(all_entry_urls))
        time.sleep(per_page_delay)

    return downloaded


# Back-compat alias for the public name referenced elsewhere.
fetch_ccel = fetch_entries


def build_cache_from_html(cache_dir: Path, json_path: Path) -> int:
    """Parse every HTML file in ``cache_dir`` and write the JSON cache."""
    entries = list(parse_entries_from_dir(cache_dir))
    return save_json_cache(entries, json_path)
