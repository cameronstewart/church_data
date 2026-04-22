"""Post-process the raw crawl output at ``data/webs/raw/{domain}/`` into extracts.

The focused / full-site crawl leaves pristine ``.md`` + optional ``.html``
siblings under each category folder. This module derives structured
artifacts from them without mutating the originals, writing into a
parallel ``data/webs/processed/{domain}/`` tree:

  data/webs/
    raw/{domain}/
      crawl.json, crawl-history.jsonl, provenance/, homepage/, sermons/ ...
    processed/{domain}/
      extracts.json            # summary + counts (mirrors site_extracts DB row)
      articles.jsonl           # one JSON per page with title/category/word_count/author
      links.jsonl              # every link: source_page, href, label, kind, is_external
      emails.json              # deduped mailto: targets
      phones.json              # deduped tel: targets
      socials.json             # facebook/instagram/twitter/tiktok/linkedin rollup
      podcasts.json            # podbean/buzzsprout/subsplash/anchor candidates
      feeds.json               # RSS/Atom candidates (/feed, /rss, .xml)
      youtube.json             # YouTube channel/video links
      navigation.json          # parsed nav tree (if the crawler wrote one)
      cleaned-markdown/        # nav-stripped mirror of the category tree
        homepage/index.md
        sermons/{slug}.md

Re-running is idempotent: ``processed/{domain}/`` is wiped and rebuilt.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlparse

from . import extract as extract_mod

logger = logging.getLogger(__name__)


# --- Link-kind classifier ---------------------------------------------------

# Substring matchers on the normalised target URL. Order matters: the first
# matching kind wins. All kinds are mutually exclusive.
_SOCIAL_HOSTS: tuple[str, ...] = (
    "facebook.com", "fb.com", "instagram.com", "twitter.com", "x.com",
    "tiktok.com", "linkedin.com", "threads.net", "bsky.app",
    "pinterest.com", "snapchat.com",
)

_PODCAST_HOSTS: tuple[str, ...] = (
    "podbean.com", "buzzsprout.com", "subsplash.com", "podcasts.subsplash.com",
    "anchor.fm", "acast.com", "simplecast.com", "libsyn.com",
    "transistor.fm", "captivate.fm", "blubrry.com", "audioboom.com",
    "redcircle.com", "fireside.fm", "pinecast.com", "castos.com",
    "megaphone.fm", "omny.fm", "jellycast.com", "sermonaudio.com",
    "podcasts.apple.com", "spotify.com/show", "iheart.com/podcast",
    "open.spotify.com/show", "music.amazon.com/podcasts",
)

# YouTube hosts are identified separately so the dispatcher can treat them
# as potential channel-feed sources even when they aren't "social".
_YOUTUBE_HOSTS: tuple[str, ...] = (
    "youtube.com", "youtu.be",
)

_RSS_PATH_HINTS: tuple[str, ...] = (
    "/feed", "/rss", "feed.xml", "rss.xml", "podcast.xml", "atom.xml",
    "itunes.rss", "/feed.atom", "/feed.rss",
)

# False-positive guards for RSS classification. Image extensions hit the
# "/rss" hint via paths like ``/assets/rss.png``; validator hosts publish
# ``/feed/check.cgi``-style URLs that are not feeds themselves.
_RSS_NONFEED_EXTENSIONS: tuple[str, ...] = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".css", ".js",
)
_RSS_NONFEED_HOSTS: tuple[str, ...] = (
    "validator.w3.org",
    "feedvalidator.org",
)


def classify_link_kind(link: dict) -> str:
    """Return one of: youtube | podcast | social | rss | pdf | email | phone | web.

    Relative paths (``/docs/thing.pdf``) flow through the path-based rules
    so an in-site PDF or ``/feed`` is classified correctly.
    """
    scheme = link.get("scheme") or ""
    target = (link.get("target") or "").lower()

    if scheme == "mailto":
        return "email"
    if scheme == "tel":
        return "phone"
    if scheme == "anchor":
        return "anchor"
    # data:/javascript: — no meaningful classification available.
    if scheme not in ("http", "https", "other"):
        return "web"

    parsed = urlparse(target)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    # For a relative link the scheme column is "other" and ``parsed.path``
    # is the whole string — that's what we want for path-hint matching.
    path = parsed.path or target

    if host and any(
        host == h.split("/")[0] or host.endswith("." + h.split("/")[0])
        for h in _YOUTUBE_HOSTS
    ):
        return "youtube"
    for podhost in _PODCAST_HOSTS:
        if podhost in target:
            return "podcast"
    if host:
        for sochost in _SOCIAL_HOSTS:
            if host == sochost or host.endswith("." + sochost):
                return "social"

    if path.endswith(".pdf"):
        return "pdf"
    if any(hint in target for hint in _RSS_PATH_HINTS):
        # Guard against image/static-asset paths that happen to contain /rss
        # and against validator hosts that serve feed-check endpoints.
        if any(path.endswith(ext) for ext in _RSS_NONFEED_EXTENSIONS):
            return "web"
        if host and any(host == h or host.endswith("." + h) for h in _RSS_NONFEED_HOSTS):
            return "web"
        return "rss"

    return "web"


# --- Navigation strip -------------------------------------------------------

_NAV_MARKER_RE = re.compile(
    r"^\s*(?:#{1,3}\s+(?:main\s+menu|navigation|site\s+menu|primary\s+menu|top\s+menu)\s*$)",
    re.IGNORECASE | re.MULTILINE,
)


_NAV_LINK_ONLY_RE = re.compile(r"^\s*\[[^\]]{0,80}\]\([^)]+\)\s*$")
_NAV_SHORT_LABEL_RE = re.compile(r"^\s*[\w\s&,'.-]{1,30}\s*$")


def _skip_leading_nav(md: str) -> str:
    """Drop the block of link-only lines at the top of a page.

    Many themed church sites (Squarespace, Wix, theme-heavy WordPress)
    render their global nav as a sequence of bare ``[Label](/url)`` lines
    with no wrapping heading. Everything up to the first substantive
    content line — an H1/H2 heading, a paragraph of real text — is nav.

    "Real text" heuristic: a line with 10+ words that isn't just a link.
    """
    lines = md.split("\n")
    cut = 0
    for idx, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            continue
        # H1 or H2 heading ends the nav block.
        if line.startswith("# ") or line.startswith("## "):
            cut = idx
            break
        # Link-only line → definitely nav.
        if _NAV_LINK_ONLY_RE.match(line):
            continue
        # Image-only markdown (common in nav/hero headers) → nav.
        if line.startswith("![") or line.startswith("[!["):
            continue
        # Short label (section divider like "Ministry", "Giving") → nav.
        if _NAV_SHORT_LABEL_RE.match(line) and len(line.split()) <= 3:
            continue
        # Real prose line (10+ words OR any line with normal punctuation).
        words = len(line.split())
        if words >= 10:
            cut = idx
            break
    else:
        cut = len(lines)
    return "\n".join(lines[cut:])


def strip_navigation(md: str) -> str:
    """Return ``md`` with any navigation section removed.

    Two cuts applied in order:
      1. Leading block of link-only / short-label lines removed (catches
         themed-site nav that has no heading marker).
      2. If an explicit ``## Main Menu`` / ``## Navigation`` heading
         appears mid-document (footer-as-nav pattern), everything from
         there onwards is dropped.
    """
    md = _skip_leading_nav(md)
    match = _NAV_MARKER_RE.search(md)
    if match:
        md = md[: match.start()]
    return md.strip() + "\n"


# --- Runner ----------------------------------------------------------------


@dataclass
class SiteExtractResult:
    domain: str
    website: str
    n_pages: int = 0
    n_words: int = 0
    n_links: int = 0
    n_internal: int = 0
    n_external: int = 0
    n_emails: int = 0
    n_phones: int = 0
    n_socials: int = 0
    n_youtube_links: int = 0
    n_podcast_links: int = 0
    n_rss_links: int = 0
    n_pdf_links: int = 0
    n_nav_items: int = 0
    errors: list[str] = field(default_factory=list)

    def to_row(self, *, church_id: Optional[int] = None) -> dict:
        return {
            "website": self.website,
            "church_id": church_id,
            "domain": self.domain,
            "n_pages": self.n_pages,
            "n_words": self.n_words,
            "n_links": self.n_links,
            "n_internal": self.n_internal,
            "n_external": self.n_external,
            "n_emails": self.n_emails,
            "n_phones": self.n_phones,
            "n_socials": self.n_socials,
            "n_youtube_links": self.n_youtube_links,
            "n_podcast_links": self.n_podcast_links,
            "n_rss_links": self.n_rss_links,
            "n_pdf_links": self.n_pdf_links,
            "n_nav_items": self.n_nav_items,
        }


_CATEGORY_DIRS: tuple[str, ...] = (
    "homepage", "sermons", "beliefs", "governance", "staff", "about",
)

# Folders under data/webs/raw/{domain}/ that are NOT raw page markdown.
# ``extracts/`` is kept in case a legacy run left one inside the raw tree.
_SKIP_DIRS: frozenset[str] = frozenset({"extracts", "provenance", "_raw"})


def _iter_page_md_files(domain_dir: Path) -> Iterable[tuple[Path, str]]:
    """Yield ``(md_path, category)`` for every crawled page under ``domain_dir``."""
    for category_dir in sorted(domain_dir.iterdir()):
        if not category_dir.is_dir() or category_dir.name in _SKIP_DIRS:
            continue
        category = category_dir.name
        for md_path in sorted(category_dir.rglob("*.md")):
            yield md_path, category


def _infer_base_url(domain: str, crawl_json: Optional[Path] = None) -> str:
    if crawl_json and crawl_json.exists():
        try:
            data = json.loads(crawl_json.read_text(encoding="utf-8"))
            url = data.get("base_url")
            if url:
                return url
        except Exception:
            pass
    return f"https://{domain}"


def _word_count(body: str) -> int:
    return len(re.findall(r"\b\w+\b", body))


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2), encoding="utf-8")


def _write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def extract_domain(
    domain_dir: Path,
    *,
    out_dir: Optional[Path] = None,
) -> SiteExtractResult:
    """Run the post-processing pipeline for one ``data/webs/raw/{domain}/`` folder.

    Raw crawl output lives under ``domain_dir`` and stays pristine. Derived
    artifacts land under ``out_dir/{domain}/`` — wipe-and-rebuild on every
    call so stale files never linger. When ``out_dir`` is None, defaults
    to ``domain_dir.parent.parent / "processed"`` so the standard
    ``data/webs/raw/{domain}/`` → ``data/webs/processed/{domain}/`` mapping
    just works.
    """
    domain = domain_dir.name
    crawl_json = domain_dir / "crawl.json"
    base_url = _infer_base_url(domain, crawl_json)
    result = SiteExtractResult(domain=domain, website=base_url)

    if out_dir is None:
        # domain_dir is data/webs/raw/{domain}; out becomes data/webs/processed/{domain}.
        out_dir = domain_dir.parent.parent / "processed"
    extracts_dir = out_dir / domain

    # Wipe + rebuild so stale files never linger across reruns.
    if extracts_dir.exists():
        for child in extracts_dir.rglob("*"):
            if child.is_file():
                try:
                    child.unlink()
                except Exception:
                    pass
    extracts_dir.mkdir(parents=True, exist_ok=True)

    articles: list[dict] = []
    all_links: list[dict] = []
    cleaned_root = extracts_dir / "cleaned-markdown"

    for md_path, category in _iter_page_md_files(domain_dir):
        try:
            text = md_path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            result.errors.append(f"read {md_path}: {exc}")
            continue

        # Build a best-effort page URL so link extractor's is_external logic
        # works. Category folder name + filename stem is the closest proxy.
        rel = md_path.relative_to(domain_dir)
        if md_path.stem == "index":
            page_url = base_url.rstrip("/") + "/"
        else:
            page_url = base_url.rstrip("/") + "/" + rel.as_posix().rsplit(".md", 1)[0]

        # Extract links from the RAW markdown so nav links — the most
        # reliable source of "this site has a YouTube channel / Facebook
        # page" signals — stay in the inventory. Content analysis uses
        # the nav-stripped body below.
        cleaned_body = strip_navigation(text)
        article = extract_mod.extract_article(cleaned_body, page_url)
        article["category"] = category
        article["word_count"] = _word_count(cleaned_body)
        # Separate record for articles.jsonl so downstream code can join
        # back to the raw file without re-deriving the path.
        article_record = {**article, "source_page": str(rel)}
        articles.append(article_record)

        # Persist cleaned markdown mirror with a YAML front-matter header
        # so downstream tooling (dashboard, topic models, hand review)
        # gets url / title / category / source without re-parsing the body.
        cleaned_path = cleaned_root / rel
        cleaned_path.parent.mkdir(parents=True, exist_ok=True)
        front_matter = extract_mod._yaml_block(article, source=str(rel))
        cleaned_path.write_text(
            front_matter + "\n" + cleaned_body, encoding="utf-8",
        )

        md_links = extract_mod.extract_links(text, page_url)
        # crawl4ai's markdown generator strips anchors in footers, nav,
        # and iframe embeds — i.e. exactly where YouTube/podcast/social
        # links tend to live. If the sibling .html was kept (--keep-raw),
        # parse that too and union the links, deduped by (scheme, target).
        html_sibling = md_path.with_suffix(".html")
        html_links: list[dict] = []
        if html_sibling.exists():
            try:
                html_body = html_sibling.read_text(encoding="utf-8", errors="replace")
                html_links = extract_mod.extract_links_html(html_body, page_url)
            except Exception as exc:
                result.errors.append(f"html {html_sibling}: {exc}")

        seen_keys: set[tuple[str, str]] = set()
        for link in md_links + html_links:
            key = (link.get("scheme", ""), link.get("target", ""))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            link["category"] = category
            link["kind"] = classify_link_kind(link)
            all_links.append(link)

    result.n_pages = len(articles)
    result.n_words = sum(a.get("word_count", 0) for a in articles)

    # Roll up link kinds.
    kind_counts: Counter[str] = Counter()
    internal = external = 0
    socials_rollup: dict[str, dict] = {}
    for link in all_links:
        kind_counts[link["kind"]] += 1
        if link["kind"] in ("email", "phone", "anchor"):
            continue
        if link.get("is_external"):
            external += 1
        else:
            internal += 1

        if link["kind"] == "social":
            host = (urlparse(link["target"]).hostname or "").lower().removeprefix("www.")
            entry = socials_rollup.setdefault(host, {
                "host": host, "count": 0, "examples": [],
            })
            entry["count"] += 1
            if len(entry["examples"]) < 3:
                entry["examples"].append(link["target"])

    result.n_links = sum(1 for l in all_links if l["kind"] != "anchor")
    result.n_internal = internal
    result.n_external = external
    result.n_emails = kind_counts.get("email", 0)
    result.n_phones = kind_counts.get("phone", 0)
    result.n_socials = kind_counts.get("social", 0)
    result.n_youtube_links = kind_counts.get("youtube", 0)
    result.n_podcast_links = kind_counts.get("podcast", 0)
    result.n_rss_links = kind_counts.get("rss", 0)
    result.n_pdf_links = kind_counts.get("pdf", 0)

    # Deduped rollups.
    rollups = extract_mod.aggregate_links(all_links)
    emails = rollups.get("emails", [])
    phones = rollups.get("phones", [])
    external_domains = rollups.get("external_domains", [])

    podcasts = [l for l in all_links if l["kind"] == "podcast"]
    feeds = [l for l in all_links if l["kind"] == "rss"]
    youtubes = [l for l in all_links if l["kind"] == "youtube"]

    # Navigation — prefer an explicit _navigation.md left by the crawler;
    # otherwise leave empty.
    navigation: list[dict] = []
    nav_md = domain_dir / "_navigation.md"
    if nav_md.exists():
        try:
            navigation = extract_mod.parse_navigation(
                nav_md.read_text(encoding="utf-8", errors="replace")
            )
        except Exception as exc:
            result.errors.append(f"nav parse: {exc}")
    result.n_nav_items = len(navigation)

    # Write artifacts.
    _write_jsonl(extracts_dir / "articles.jsonl", articles)
    _write_jsonl(extracts_dir / "links.jsonl", all_links)
    _write_json(extracts_dir / "emails.json", emails)
    _write_json(extracts_dir / "phones.json", phones)
    _write_json(
        extracts_dir / "socials.json",
        sorted(socials_rollup.values(), key=lambda r: -r["count"]),
    )
    _write_json(extracts_dir / "podcasts.json", podcasts)
    _write_json(extracts_dir / "feeds.json", feeds)
    _write_json(extracts_dir / "youtube.json", youtubes)
    _write_json(extracts_dir / "external_domains.json", external_domains)
    _write_json(extracts_dir / "navigation.json", navigation)

    summary = {
        **result.to_row(),
        "kind_counts": dict(kind_counts),
        "errors": result.errors,
    }
    _write_json(extracts_dir / "extracts.json", summary)

    return result


def upsert_extract(conn: sqlite3.Connection, row: dict) -> None:
    """Insert or replace a site_extracts row."""
    conn.execute(
        """INSERT INTO site_extracts (
               website, church_id, domain,
               n_pages, n_words, n_links, n_internal, n_external,
               n_emails, n_phones, n_socials,
               n_youtube_links, n_podcast_links, n_rss_links, n_pdf_links,
               n_nav_items, extracted_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                     datetime('now'))
           ON CONFLICT(website) DO UPDATE SET
               church_id = COALESCE(excluded.church_id, church_id),
               domain = excluded.domain,
               n_pages = excluded.n_pages,
               n_words = excluded.n_words,
               n_links = excluded.n_links,
               n_internal = excluded.n_internal,
               n_external = excluded.n_external,
               n_emails = excluded.n_emails,
               n_phones = excluded.n_phones,
               n_socials = excluded.n_socials,
               n_youtube_links = excluded.n_youtube_links,
               n_podcast_links = excluded.n_podcast_links,
               n_rss_links = excluded.n_rss_links,
               n_pdf_links = excluded.n_pdf_links,
               n_nav_items = excluded.n_nav_items,
               extracted_at = datetime('now')""",
        (
            row["website"], row["church_id"], row["domain"],
            row["n_pages"], row["n_words"], row["n_links"],
            row["n_internal"], row["n_external"],
            row["n_emails"], row["n_phones"], row["n_socials"],
            row["n_youtube_links"], row["n_podcast_links"],
            row["n_rss_links"], row["n_pdf_links"], row["n_nav_items"],
        ),
    )
