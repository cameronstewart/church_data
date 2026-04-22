"""Post-process crawled markdown into structured metadata.

Walks the per-site output produced by ``crawl.site.crawl_site`` (under
``data/webs/crawls/{domain}_{date}/``) and extracts:

- **Article front matter**: title, subtitle, published date, category,
  author (name + URL), hero image.
- **Events**: items under ``##### Upcoming Events`` or similar blocks.
- **Navigation**: the ``_navigation.md`` tree, parsed into hierarchical
  items.
- **Authors**: unique author name/URL pairs aggregated across articles.

The extractors are pure functions — pass them the markdown text and the
canonical page URL and they return dicts/lists. The CLI at
``church-data crawl-extract`` drives them across a whole site.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse


# ---------------------------------------------------------------------------
# Regex vocabulary
# ---------------------------------------------------------------------------

# Linked date like "[ November 16, 2021 ](https://site/2021/11/)".
DATE_LINK_RE = re.compile(
    r"\[\s*((?:January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\s+\d{1,2},\s*\d{4})\s*\]"
    r"\(([^)]+)\)"
)

# Linked category e.g. "[Bible Study and Theology](.../category/bible-study-and-theology/)"
CATEGORY_LINK_RE = re.compile(
    r"\[\s*([^\]]+?)\s*\]\(([^)]+/category/[^)]+)\)"
)

# "by [ Author Name ](author-url)" — space-tolerant; WordPress author URLs
# contain /author/ so we use that as an anchor to avoid false matches.
AUTHOR_LINK_RE = re.compile(
    r"(?:^|\n)by\s+\[\s*([^\]]+?)\s*\]\(([^)]+/author/[^)]+)\)",
    re.IGNORECASE,
)

# Hero image: standalone image link near the top of the article.
HERO_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")

# Breadcrumb row: "[Home](url)•[Category](url) •Title"
BREADCRUMB_RE = re.compile(
    r"^\[Home\]\([^)]+\)\s*[•·]\s*"       # Home crumb
    r"(?:\[[^\]]+\]\([^)]+\)\s*[•·]\s*)*"  # zero or more category crumbs
    r"([^\n]+?)$"                           # trailing title crumb (text)
)

# Any markdown link used as a fallback for "linked heading" style events.
LINK_RE = re.compile(r"\[([^\]]+?)\]\(([^)]+)\)")


def _clean_url(raw: str) -> str:
    """Strip optional title-attribute suffix like ``url "Title"`` from a link."""
    raw = raw.strip()
    # Match everything up to an unescaped whitespace followed by a quoted title.
    m = re.match(r"""^(\S+?)\s+["'][^"']*["']\s*$""", raw)
    if m:
        return m.group(1)
    return raw

# Unordered list item ("  * [Label](url)" or "- [Label](url)").
LIST_ITEM_RE = re.compile(r"^(\s*)[\*\-+]\s+(.*)$")

# Time-range line e.g. "May 8 @ 7:00 pm - 9:00 pm" or with second date.
EVENT_WHEN_RE = re.compile(
    r"^(January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\s+\d{1,2}"
    r"(?:\s+@\s+[\d:apm\s\-]+)?"
    r"(?:\s+-\s+(?:January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\s+\d{1,2}"
    r"(?:\s+@\s+[\d:apm\s\-]+)?)?$",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Article front matter
# ---------------------------------------------------------------------------


def _find_title(md: str, url: str) -> tuple[Optional[str], Optional[str]]:
    """Return ``(title, subtitle)`` using the best available signal.

    Priority:
      1. Breadcrumb trailing crumb ("Home•Category •Title").
      2. First ``# `` heading.
      3. Slug derived from the URL path as a last resort.

    The subtitle is the first ``## `` heading that follows the title, if any.
    """
    lines = md.splitlines()

    # Breadcrumb wins when present — it's the theme's canonical title.
    for line in lines:
        m = BREADCRUMB_RE.match(line.strip())
        if m:
            title = m.group(1).strip()
            # Breadcrumb also ends at •Title, but sometimes the group is a
            # link itself; strip wrappers.
            title = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", title).strip()
            subtitle = _first_h2(lines)
            return title, subtitle

    # Otherwise use the first H1.
    for i, line in enumerate(lines):
        if line.startswith("# "):
            title = line[2:].strip()
            subtitle = _first_h2(lines, start=i + 1)
            return title, subtitle

    # Fallback to URL slug → "All We Are Is Dust In The Wind".
    path = urlparse(url).path.strip("/")
    if path:
        slug = path.rsplit("/", 1)[-1]
        words = re.split(r"[-_]+", slug)
        title = " ".join(w.capitalize() for w in words if w)
        return title or None, _first_h2(lines)

    return None, _first_h2(lines)


def _first_h2(lines: list[str], *, start: int = 0) -> Optional[str]:
    for line in lines[start:]:
        if line.startswith("## ") and not line.startswith("### "):
            return line[3:].strip()
    return None


# Match a leading YAML front-matter block: ``---\n...\n---\n``.
YAML_FM_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


def parse_yaml_front_matter(md: str) -> tuple[dict, str]:
    """Return ``(front_matter_dict, body)``.

    Strips a leading ``---\n...\n---`` block if present and parses it with
    PyYAML. Returns ``({}, md)`` when there is no block or it fails to parse
    (malformed YAML shouldn't break the pipeline).
    """
    m = YAML_FM_RE.match(md)
    if not m:
        return {}, md
    try:
        import yaml  # local import keeps hot path cheap when no FM exists

        data = yaml.safe_load(m.group(1)) or {}
        if not isinstance(data, dict):
            return {}, md
    except Exception:
        return {}, md
    body = md[m.end():]
    return data, body


_YAML_TO_ARTICLE_KEYS: dict[str, str] = {
    # Accept a few common aliases so Hugo, Jekyll and Obsidian flavours all work.
    "title": "title",
    "subtitle": "subtitle",
    "description": "subtitle",
    "summary": "subtitle",
    "date": "published_date",
    "published": "published_date",
    "published_at": "published_date",
    "category": "category",
    "categories": "category",
    "section": "category",
    "author": "author_name",
    "authors": "author_name",
    "author_url": "author_url",
    "image": "hero_image",
    "cover": "hero_image",
    "hero": "hero_image",
    "hero_image": "hero_image",
}


def _normalise_fm_value(value):
    """Coerce date/datetime and lists into CSV/YAML-friendly strings."""
    import datetime as _dt

    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.isoformat()
    if isinstance(value, list):
        return ", ".join(
            (_normalise_fm_value(v) if not isinstance(v, str) else v)
            for v in value
            if v not in (None, "")
        )
    return value


def _merge_front_matter(fm: dict, article: dict) -> dict:
    """Let YAML values override regex-inferred ones when present."""
    out = dict(article)
    for raw_key, value in fm.items():
        key = _YAML_TO_ARTICLE_KEYS.get(raw_key.lower() if isinstance(raw_key, str) else "")
        if not key:
            continue
        value = _normalise_fm_value(value)
        if value in (None, ""):
            continue
        out[key] = value
    return out


def extract_article(md: str, url: str) -> dict:
    """Return a dict of article front-matter fields for a crawled page.

    If the markdown starts with a ``---`` YAML block, those values take
    precedence over regex-based extraction. This lets Hugo/Jekyll-origin
    pages provide canonical metadata while HTML-scraped pages fall back to
    the Grace-style heuristics.
    """
    fm, body = parse_yaml_front_matter(md)
    scan = body or md  # if YAML exists, scan the body for heuristics too

    title, subtitle = _find_title(scan, url)

    date_match = DATE_LINK_RE.search(scan)
    published_date = date_match.group(1) if date_match else None

    category = None
    cat_match = CATEGORY_LINK_RE.search(scan)
    if cat_match:
        category = cat_match.group(1).strip()

    author_name = author_url = None
    author_match = AUTHOR_LINK_RE.search(scan)
    if author_match:
        author_name = author_match.group(1).strip()
        author_url = author_match.group(2).strip()

    # Hero image: the first image that isn't a logo-looking reference.
    hero_image = None
    for img in HERO_IMAGE_RE.findall(scan):
        low = img.lower()
        if any(token in low for token in ("logo", "favicon", "icon", "avatar")):
            continue
        hero_image = img
        break

    # A coarse body-length metric to filter near-empty pages.
    body_chars = len(scan)

    article = {
        "url": url,
        "title": title,
        "subtitle": subtitle,
        "published_date": published_date,
        "category": category,
        "author_name": author_name,
        "author_url": author_url,
        "hero_image": hero_image,
        "body_chars": body_chars,
    }
    return _merge_front_matter(fm, article)


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


def extract_events(md: str) -> list[dict]:
    """Return events found in "Upcoming Events"-style blocks.

    Matches the Grace Qode-theme pattern where each event is a
    ``##### [Name](url)`` followed by a date/time line. Also handles the
    plain ``#### Upcoming Events`` variant by walking any link that sits
    under an "events" heading until a non-list blank line.
    """
    events: list[dict] = []
    lines = md.splitlines()
    in_block = False
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if re.match(r"^#{1,6}\s+(Upcoming Events|What'?s on|Events)\b", line, re.IGNORECASE):
            in_block = True
            i += 1
            continue

        if in_block:
            # Event heading line.
            m = re.match(r"^#{1,6}\s*\[\s*([^\]]+?)\s*\]\(([^)]+)\)\s*$", line)
            if m:
                name = m.group(1).strip()
                url = _clean_url(m.group(2))
                when: Optional[str] = None
                # Next non-empty line might be the date.
                for j in range(i + 1, min(i + 3, len(lines))):
                    cand = lines[j].strip()
                    if not cand:
                        continue
                    if EVENT_WHEN_RE.match(cand):
                        when = cand
                    break
                events.append({"name": name, "url": url, "when": when})
                i += 1
                continue

            # Terminate block on a heading that is clearly the next section,
            # or on two consecutive blanks, or on a footer-looking heading.
            if re.match(r"^#{1,6}\s+", line) and not line.startswith("#####"):
                in_block = False
            if re.match(r"^#{1,6}\s+(Contact|Footer|Beliefs|Stay in the loop)", line, re.IGNORECASE):
                in_block = False

        i += 1

    # Dedupe on (name, url) preserving first-seen.
    seen: set[tuple[str, str]] = set()
    unique: list[dict] = []
    for e in events:
        key = (e["name"], e["url"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(e)
    return unique


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------


def parse_navigation(md: str) -> list[dict]:
    """Parse ``_navigation.md`` content into a hierarchical list.

    Each node is ``{"label": str, "url": str | None, "children": [...]}``.
    Indentation is used to infer parent-child relationships.
    """
    root: list[dict] = []
    stack: list[tuple[int, list[dict]]] = [(-1, root)]

    for raw in md.splitlines():
        m = LIST_ITEM_RE.match(raw)
        if not m:
            continue
        indent = len(m.group(1).expandtabs(4))
        body = m.group(2).strip()
        link = LINK_RE.search(body)
        if link:
            label = link.group(1).strip()
            url = _clean_url(link.group(2))
        else:
            label = body
            url = None

        # Pop stack until parent has strictly less indent.
        while stack and stack[-1][0] >= indent:
            stack.pop()
        node = {"label": label, "url": url, "children": []}
        stack[-1][1].append(node)
        stack.append((indent, node["children"]))

    # Dedupe top-level items by (label, url) — WP themes often render the
    # same menu twice (desktop + mobile). Keep the first occurrence since it
    # tends to have the richer children list.
    seen: set[tuple[str, str]] = set()
    deduped: list[dict] = []
    for node in root:
        key = (node["label"], node["url"] or "")
        if key in seen:
            continue
        seen.add(key)
        deduped.append(node)
    return deduped


# ---------------------------------------------------------------------------
# Authors
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------


# Capture every markdown link on the page, including those whose label is just
# an image (``[![alt](img)](url)``) or empty.
ANY_LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")

# Raw (non-markdown) URL / email occurrences — catches "contact@x.org" lines
# and bare URLs that aren't wrapped in brackets.
BARE_EMAIL_RE = re.compile(r"(?<![\w.+-])([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})")
BARE_URL_RE = re.compile(r"(?<![\]\(\w])(https?://[^\s<>\)\"']+)")


def _classify_scheme(url: str) -> tuple[str, str]:
    """Return ``(scheme, normalised_target)`` for a link URL.

    Schemes: ``http``, ``https``, ``mailto``, ``tel``, ``anchor``, ``other``.
    The normalised target strips ``mailto:`` / ``tel:`` prefixes and lowercases
    emails; URLs keep their original form minus title attributes.
    """
    url = _clean_url(url)
    low = url.lower()
    if low.startswith("mailto:"):
        return "mailto", url[7:].strip().lower()
    if low.startswith("tel:"):
        return "tel", re.sub(r"[^\d+]", "", url[4:])
    if url.startswith("#"):
        return "anchor", url
    if low.startswith("https://"):
        return "https", url
    if low.startswith("http://"):
        return "http", url
    if low.startswith("javascript:") or low.startswith("data:"):
        return "other", url
    # Relative paths treated as internal http(s) under same-domain rollup later.
    return "other", url


def extract_links_html(html: str, page_url: str) -> list[dict]:
    """Return all links in rendered HTML, matching ``extract_links`` shape.

    Parses ``<a href>`` and ``<iframe src>`` — the latter covers embedded
    YouTube/SoundCloud/Spotify players that markdown generators drop. Also
    picks up bare ``mailto:`` and ``http(s)://`` URLs in text nodes for
    parity with the markdown extractor.

    Needed because crawl4ai's markdown generator strips links from certain
    contexts (footers, nav bars, iframes), so socials/YouTube/podcast links
    on a themed Squarespace/Wix site never reach the markdown. When the
    crawl was run with ``--keep-raw``, the sibling ``.html`` has them all.
    """
    from bs4 import BeautifulSoup

    host = (urlparse(page_url).hostname or "").lower().removeprefix("www.")
    seen: dict[tuple[str, str], dict] = {}

    def _record(label: str, url: str):
        if not url or not url.strip():
            return
        scheme, target = _classify_scheme(url.strip())
        key = (scheme, target)
        if key in seen:
            return
        is_external = False
        if scheme in ("http", "https"):
            link_host = (urlparse(target).hostname or "").lower().removeprefix("www.")
            is_external = bool(link_host) and link_host != host
        seen[key] = {
            "scheme": scheme,
            "target": target,
            "label": (label or "").strip(),
            "is_external": is_external,
            "source_page": page_url,
        }

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")

    for a in soup.find_all("a", href=True):
        _record(a.get_text(" ", strip=True), a["href"])
    for iframe in soup.find_all("iframe", src=True):
        _record(iframe.get("title", "") or iframe.get("aria-label", ""), iframe["src"])

    # Bare emails + URLs in visible text (footer contact lines, plain-text
    # social handles rendered outside <a> tags).
    text = soup.get_text(" ", strip=True)
    for m in BARE_EMAIL_RE.finditer(text):
        _record("", "mailto:" + m.group(1))
    for m in BARE_URL_RE.finditer(text):
        _record("", m.group(1))

    return list(seen.values())


def extract_links(md: str, page_url: str) -> list[dict]:
    """Return all links on a page, with scheme classification.

    A link is a markdown ``[label](url)`` or a bare ``mailto:``/``http``
    occurrence in body text. Results are deduped per-page by ``(target, scheme)``
    with the first observed label retained.
    """
    host = (urlparse(page_url).hostname or "").lower().removeprefix("www.")
    seen: dict[tuple[str, str], dict] = {}

    def _record(label: str, url: str):
        scheme, target = _classify_scheme(url)
        key = (scheme, target)
        if key in seen:
            return
        is_external = False
        if scheme in ("http", "https"):
            link_host = (urlparse(url).hostname or "").lower().removeprefix("www.")
            is_external = bool(link_host) and link_host != host
        seen[key] = {
            "scheme": scheme,
            "target": target,
            "label": label.strip(),
            "is_external": is_external,
            "source_page": page_url,
        }

    for label, url in ANY_LINK_RE.findall(md):
        if not url.strip():
            continue
        _record(label, url)

    # Bare emails / URLs in plain text.
    for m in BARE_EMAIL_RE.finditer(md):
        _record("", "mailto:" + m.group(1))
    for m in BARE_URL_RE.finditer(md):
        _record("", m.group(1))

    return list(seen.values())


def aggregate_links(site_links: list[dict]) -> dict[str, list[dict]]:
    """Roll up per-page links into three deduped views.

    - ``emails``:   one row per email, source_pages concatenated.
    - ``phones``:   one row per normalised phone number.
    - ``external_domains``: unique external hostnames with link counts.
    """
    emails: dict[str, dict] = {}
    phones: dict[str, dict] = {}
    ext_domains: dict[str, dict] = {}

    for row in site_links:
        scheme = row["scheme"]
        target = row["target"]
        src = row["source_page"]
        if scheme == "mailto":
            e = emails.setdefault(target, {"email": target, "source_pages": []})
            e["source_pages"].append(src)
        elif scheme == "tel":
            p = phones.setdefault(target, {"phone": target, "source_pages": []})
            p["source_pages"].append(src)
        elif scheme in ("http", "https") and row["is_external"]:
            host = (urlparse(target).hostname or "").lower().removeprefix("www.")
            if not host:
                continue
            d = ext_domains.setdefault(host, {"domain": host, "link_count": 0, "sample_url": target})
            d["link_count"] += 1

    for bag in (emails, phones):
        for row in bag.values():
            row["source_pages_count"] = len(set(row["source_pages"]))
            row["source_pages"] = ";".join(sorted(set(row["source_pages"])))

    return {
        "emails": sorted(emails.values(), key=lambda r: r["email"]),
        "phones": sorted(phones.values(), key=lambda r: r["phone"]),
        "external_domains": sorted(
            ext_domains.values(), key=lambda r: -r["link_count"]
        ),
    }


def aggregate_authors(articles: list[dict]) -> list[dict]:
    """Collapse a list of article dicts into ``[{name, url, article_count}]``."""
    counts: dict[tuple[str, str], int] = {}
    for row in articles:
        name = row.get("author_name")
        url = row.get("author_url")
        if not name:
            continue
        key = (name, url or "")
        counts[key] = counts.get(key, 0) + 1
    return [
        {"name": name, "url": url or None, "article_count": n}
        for (name, url), n in sorted(counts.items(), key=lambda kv: -kv[1])
    ]


# ---------------------------------------------------------------------------
# Site walker
# ---------------------------------------------------------------------------


def _infer_page_url(site_dir: Path, md_file: Path, base_url: str) -> str:
    """Reconstruct the original URL for a crawled markdown file.

    The crawler writes ``url_to_filename(url).md`` under optional subfolders.
    Reverse the naming: ``about-team.md`` → ``<base>/about/team/``.
    """
    rel = md_file.relative_to(site_dir).with_suffix("")
    slug_path = str(rel)
    # Our file naming flattens nested paths via "-". That's lossy: we can't
    # perfectly reverse it. The safest reconstruction is base_url + "/" + slug
    # + "/", which is enough for sorting/keying; the original URL already
    # appears inside the markdown footer/body when present.
    slug = slug_path.replace("\\", "/")
    if slug.lower() == "homepage":
        return base_url.rstrip("/") + "/"
    return base_url.rstrip("/") + "/" + slug + "/"


def extract_site(site_dir: Path, base_url: str) -> dict:
    """Run every extractor across a crawled site and return aggregated results.

    Returns a dict with keys ``articles``, ``events``, ``authors``, ``navigation``.
    """
    articles: list[dict] = []
    events_by_page: dict[str, list[dict]] = {}
    navigation: list[dict] = []
    all_links: list[dict] = []

    for md_file in sorted(site_dir.rglob("*.md")):
        text = md_file.read_text(encoding="utf-8", errors="replace")
        if md_file.name == "_navigation.md":
            navigation = parse_navigation(text)
            continue
        url = _infer_page_url(site_dir, md_file, base_url)
        articles.append(extract_article(text, url))
        page_events = extract_events(text)
        if page_events:
            events_by_page[url] = page_events
        all_links.extend(extract_links(text, url))

    # Aggregate events — same event often repeats on every page. Track which
    # pages sourced it.
    events_agg: dict[tuple[str, str], dict] = {}
    for src_url, evs in events_by_page.items():
        for e in evs:
            key = (e["name"], e["url"])
            if key not in events_agg:
                events_agg[key] = {
                    "name": e["name"],
                    "url": e["url"],
                    "when": e.get("when"),
                    "source_pages": [src_url],
                }
            else:
                events_agg[key]["source_pages"].append(src_url)

    events_list = sorted(events_agg.values(), key=lambda r: -len(r["source_pages"]))

    authors = aggregate_authors(articles)
    link_rollups = aggregate_links(all_links)

    return {
        "articles": articles,
        "events": events_list,
        "authors": authors,
        "navigation": navigation,
        "links": all_links,
        "emails": link_rollups["emails"],
        "phones": link_rollups["phones"],
        "external_domains": link_rollups["external_domains"],
    }


# ---------------------------------------------------------------------------
# YAML front-matter writer
# ---------------------------------------------------------------------------


_FM_ORDER = (
    "url",
    "title",
    "subtitle",
    "published_date",
    "category",
    "author_name",
    "author_url",
    "hero_image",
    "source",
)


def _yaml_block(article: dict, *, source: str | None = None) -> str:
    """Render a YAML front-matter block for an article dict.

    Uses ``yaml.safe_dump`` with ``sort_keys=False`` so our canonical
    ordering sticks. Only non-empty fields are written.
    """
    import yaml

    row = {**article}
    if source:
        row["source"] = source

    ordered = {k: row[k] for k in _FM_ORDER if row.get(k) not in (None, "")}
    # Preserve any extra keys that came from input YAML (e.g. tags) so they
    # round-trip.
    extras = {
        k: v
        for k, v in row.items()
        if k not in _FM_ORDER and k != "body_chars" and v not in (None, "")
    }
    ordered.update(extras)

    body = yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True).rstrip()
    return f"---\n{body}\n---\n"


def write_with_front_matter(site_dir: Path, out_dir: Path, base_url: str) -> int:
    """Write ``{raw}.md`` copies with a leading YAML header to ``out_dir``.

    Preserves the original subfolder layout. Skips ``_navigation.md``.
    Returns the number of files written.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for md_file in sorted(site_dir.rglob("*.md")):
        if md_file.name == "_navigation.md":
            continue
        text = md_file.read_text(encoding="utf-8", errors="replace")
        _existing_fm, body = parse_yaml_front_matter(text)
        url = _infer_page_url(site_dir, md_file, base_url)
        article = extract_article(text, url)
        rel = md_file.relative_to(site_dir)
        dest = out_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(
            _yaml_block(article, source=str(rel)) + "\n" + body.lstrip("\n"),
            encoding="utf-8",
        )
        written += 1
    return written
