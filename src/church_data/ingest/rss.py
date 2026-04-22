"""Parse church sermon RSS feeds into normalized sermon records.

Handles the three feed variants seen in the source notebook (standard RSS,
iTunes RSS, Podbean/Jellycast) via defensive attribute access — feedparser
normalizes most fields but audio enclosures and iTunes-specific tags need
explicit handling.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Iterable, Optional

import feedparser
import httpx

# Hard per-feed network timeout. Without this, feedparser's built-in fetch
# will hang indefinitely on slow/dead hosts (we saw a backfill stall on a
# single feed for 15+ minutes).
_FEED_HTTP_TIMEOUT = 20.0
_FEED_USER_AGENT = "church-data/0.1 (+https://github.com/)"

logger = logging.getLogger(__name__)


@dataclass
class ParsedSermon:
    title: str
    guid: str
    author: Optional[str] = None
    preacher: Optional[str] = None
    summary: Optional[str] = None
    sermon_date: Optional[date] = None
    published_at: Optional[datetime] = None
    audio_url: Optional[str] = None
    duration_seconds: Optional[int] = None
    source_link: Optional[str] = None
    series_name: Optional[str] = None
    episode_number: Optional[int] = None
    image_url: Optional[str] = None
    keywords: Optional[str] = None
    transcript_url: Optional[str] = None


def _parse_itunes_duration(raw: Optional[str]) -> Optional[int]:
    """Convert iTunes duration strings to seconds.

    Accepts 'HH:MM:SS', 'MM:SS', or plain seconds.
    """
    if not raw:
        return None
    raw = str(raw).strip()
    if raw.isdigit():
        return int(raw)
    parts = raw.split(":")
    try:
        parts_int = [int(p) for p in parts]
    except ValueError:
        return None
    if len(parts_int) == 3:
        h, m, s = parts_int
        return h * 3600 + m * 60 + s
    if len(parts_int) == 2:
        m, s = parts_int
        return m * 60 + s
    if len(parts_int) == 1:
        return parts_int[0]
    return None


def _published_datetime(entry) -> Optional[datetime]:
    # feedparser exposes a parsed time tuple when available.
    pp = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
    if pp:
        try:
            return datetime(*pp[:6], tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return None
    return None


def _first_audio_enclosure(entry) -> Optional[str]:
    enclosures = getattr(entry, "enclosures", None) or []
    for enc in enclosures:
        href = enc.get("href") or enc.get("url")
        ctype = (enc.get("type") or "").lower()
        if href and (ctype.startswith("audio") or not ctype):
            return href
    # feedparser also exposes a 'links' list which may contain the enclosure.
    for link in getattr(entry, "links", []) or []:
        if link.get("rel") == "enclosure":
            href = link.get("href")
            ctype = (link.get("type") or "").lower()
            if href and (ctype.startswith("audio") or not ctype):
                return href
    # Media RSS / YouTube Atom fallback: <media:content url="..." />.
    # YouTube feeds carry no enclosure and no <link rel="enclosure">, but
    # feedparser surfaces <media:content> as entry.media_content (list of
    # dicts) on Atom feeds in the Yahoo Media RSS namespace.
    for media in getattr(entry, "media_content", None) or []:
        href = media.get("url") if isinstance(media, dict) else getattr(media, "url", None)
        if href:
            return href
    return None


def _get(entry, key: str):
    """Safely fetch a feedparser entry attribute that may also be dict-like."""
    if hasattr(entry, "get"):
        try:
            val = entry.get(key)
            if val is not None:
                return val
        except Exception:
            pass
    return getattr(entry, key, None)


_ORG_KEYWORD_RE = re.compile(
    r"\b(?:"
    r"Church|Churches|Chapel|Cathedral|Parish|Congregation|Assembly|"
    r"Ministries|Ministry|"
    r"Society|Association|Fellowship|Covenant|Campus|"
    r"Radio|Broadcasting|Corporation|Corp|International|Global|"
    r"Centre|Center|"
    r"Podcast|Network|Channel|Media|Productions|Studios|"
    r"Ltd|Inc|Trust|Foundation|Institute|College|Seminary|"
    # Common church-name components that rarely occur as human names
    r"Christ|Gospel|Grace|Trinity|Kingdom|Bible|Word|Life|"
    # Denominational adjectives used as church-name shorthand
    r"Anglican|Baptist|Catholic|Pentecostal|Presbyterian|Methodist|"
    r"Lutheran|Uniting|Reformed|Orthodox|Evangelical|Adventist"
    r")\b",
    re.IGNORECASE,
)

_ORG_PREFIX_RE = re.compile(r"^\s*(?:St\.?|Saint)\s+[A-Z]", re.IGNORECASE)

_ORG_SINGLE_TOKEN = {
    "podcast", "sermons", "audio", "admin", "unknown",
    "catholic", "anglican", "baptist", "pentecostal", "presbyterian",
    "orthodox", "lutheran", "methodist", "uniting", "reformed",
}

# Honorifics / titles that make a single token acceptable as a speaker.
# ``Rev``, ``Pastor``, ``Dr`` etc. may lead multi-token names; we also
# permit them as a prefix to require a surname to follow.
_HONORIFIC_PREFIX_RE = re.compile(
    r"^(?:The\s+)?(?:Most\s+|Very\s+)?"
    r"(?:Rev(?:erend)?|Pastor|Dr|Fr|Br(?:other)?|Sr|Sister|Bishop|Deacon|Elder|"
    r"Mr|Mrs|Ms|Mx|Archbishop)\.?\s+\S",
    re.IGNORECASE,
)

# URL / email / filesystem-ish tokens: these are never a preacher.
_URL_EMAIL_RE = re.compile(
    r"(?:@|https?://|www\.|\.com\b|\.org\b|\.au\b|\.net\b|/)"
)

# Slug-like single tokens: all lowercase, no spaces, length > 5, letters only.
# Covers `stbenedictsburwood`, `new-covenant-opc`, etc.
_SLUG_SINGLE_TOKEN_RE = re.compile(r"^[a-z][a-z0-9]*(?:[-_.][a-z0-9]+)*$")

# ALL-CAPS acronym, 2-6 chars, no spaces. Covers `BPCWA`, `SHP`, `OPC`, etc.
_ACRONYM_RE = re.compile(r"^[A-Z]{2,6}$")

# "The Audiobook Vault: Catholic" / "Penrith Anglican - Sermons" style —
# show titles with a separator. Real names rarely contain ``:`` or `` - ``.
_SHOW_SEPARATOR_RE = re.compile(r"[:|]|\s-\s")


def _looks_like_org(name: str) -> bool:
    """Heuristic: does this string look like a podcast owner / church name
    rather than an individual speaker? Many church feeds put the channel's
    name into per-item <itunes:author>, which is useless as a preacher.

    The filter is deliberately aggressive — we'd rather drop a genuine
    preacher than keep an acronym or channel name in the field, because
    downstream analytics group by this value.
    """
    name = (name or "").strip()
    if not name:
        return True
    if _URL_EMAIL_RE.search(name):
        return True
    if _ORG_KEYWORD_RE.search(name):
        return True
    if _ORG_PREFIX_RE.match(name):
        return True
    if _SHOW_SEPARATOR_RE.search(name):
        return True
    # Multi-token checks
    if " " in name:
        # Honorific+name is allowed; otherwise require title-case on every
        # word token (particles like `van`, `de`, `la` excepted).
        if _HONORIFIC_PREFIX_RE.match(name):
            return False
        particles = {"van", "de", "la", "du", "den", "der", "von", "of", "the", "y"}
        for i, tok in enumerate(name.split()):
            stripped = tok.strip(".,-'")
            if not stripped:
                continue
            # Particles are only legal in non-leading positions — a real
            # name doesn't start with ``the`` or ``of``.
            if stripped.lower() in particles:
                if i == 0:
                    return True
                continue
            # Disallow tokens that aren't capitalised (e.g. `the Audiobook`).
            if not stripped[0].isupper():
                return True
            # Disallow tokens that are an all-uppercase acronym (>=3 chars)
            # appearing mid-string — these signal a channel name not a person.
            if stripped.isupper() and len(stripped) >= 3:
                return True
        return False
    # Single-token fallthrough
    low = name.lower()
    if low in _ORG_SINGLE_TOKEN or low.endswith("preaching"):
        return True
    if _ACRONYM_RE.match(name):
        return True
    if _SLUG_SINGLE_TOKEN_RE.match(name) and len(name) > 5:
        return True
    return False


def _preacher(entry) -> Optional[str]:
    """Item-level speaker. Prefer per-item itunes:author; fall back to author.
    Reject values that look like an organisation/channel name."""
    val = _get(entry, "itunes_author") or _get(entry, "author")
    if not val:
        return None
    val = str(val).strip()
    if not val or _looks_like_org(val):
        return None
    return val


def _episode_number(entry) -> Optional[int]:
    raw = _get(entry, "itunes_episode")
    if raw is None:
        return None
    raw = str(raw).strip()
    return int(raw) if raw.isdigit() else None


def _series_name(entry) -> Optional[str]:
    """Series/season name. Podcasting 2.0 `<podcast:season name="...">` is
    preferred. `<itunes:season>` is numeric by spec so we reject bare digits
    as they are season numbers, not series labels."""
    ps = _get(entry, "podcast_season")
    if ps is not None:
        name = ps.get("name") if isinstance(ps, dict) else getattr(ps, "name", None)
        if name:
            name = str(name).strip()
            if name and not name.isdigit():
                return name
    season = _get(entry, "itunes_season")
    if season:
        season = str(season).strip()
        if season and not season.isdigit():
            return season
    return None


def _item_image_url(entry) -> Optional[str]:
    """Per-item artwork URL from `<itunes:image href="..."/>`.

    Falls back to `<media:thumbnail url="..."/>` for YouTube Atom and
    Media-RSS feeds that don't carry an iTunes image.
    """
    img = _get(entry, "image")
    if img:
        if isinstance(img, dict):
            href = img.get("href") or img.get("url")
        else:
            href = getattr(img, "href", None) or getattr(img, "url", None)
        if href:
            return str(href)
    # Some feeds use itunes_image directly on the item.
    it_img = _get(entry, "itunes_image")
    if isinstance(it_img, dict):
        href = it_img.get("href") or it_img.get("url")
        if href:
            return href
    elif it_img:
        href = getattr(it_img, "href", None) or getattr(it_img, "url", None)
        if href:
            return href
    # Media RSS / YouTube Atom fallback: <media:thumbnail url="..."/>.
    thumbs = getattr(entry, "media_thumbnail", None) or []
    for thumb in thumbs:
        href = thumb.get("url") if isinstance(thumb, dict) else getattr(thumb, "url", None)
        if href:
            return href
    return None


def _keywords(entry) -> Optional[str]:
    raw = _get(entry, "itunes_keywords")
    if raw:
        raw = str(raw).strip()
        if raw:
            return raw
    # feedparser also surfaces <category> / <itunes:category> as tags.
    tags = getattr(entry, "tags", None) or []
    terms = []
    for t in tags:
        term = t.get("term") if isinstance(t, dict) else getattr(t, "term", None)
        if term:
            term = str(term).strip()
            if term:
                terms.append(term)
    return ", ".join(terms) if terms else None


def _transcript_url(entry) -> Optional[str]:
    """Podcasting 2.0 `<podcast:transcript url="..." type="..."/>` (if the
    installed feedparser version parses the podcast namespace)."""
    t = _get(entry, "podcast_transcript")
    if t is None:
        return None
    if isinstance(t, dict):
        return t.get("url") or t.get("href")
    return getattr(t, "url", None) or getattr(t, "href", None)


def _extract_guid(entry, fallback_title: str, feed_url: str) -> str:
    guid = getattr(entry, "id", None) or getattr(entry, "guid", None)
    if guid:
        return str(guid)
    link = getattr(entry, "link", None)
    if link:
        return str(link)
    # Last-resort: stable hash of title + feed url.
    base = f"{feed_url}::{fallback_title}"
    return f"synthetic:{re.sub(r'[^a-zA-Z0-9]+', '-', base)[:200]}"


@dataclass
class FeedFetch:
    """Result of an HTTP feed fetch with conditional-GET metadata."""
    body: Optional[bytes]
    status_code: int
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    not_modified: bool = False  # True when server returned 304
    error: Optional[str] = None


def fetch_feed(
    feed_url: str,
    *,
    etag: Optional[str] = None,
    last_modified: Optional[str] = None,
) -> FeedFetch:
    """HTTP-fetch a feed with conditional-GET headers.

    Sends If-None-Match / If-Modified-Since if provided. A 304 response
    returns ``not_modified=True`` with ``body=None``.
    """
    headers: dict[str, str] = {"User-Agent": _FEED_USER_AGENT}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    try:
        resp = httpx.get(
            feed_url,
            timeout=_FEED_HTTP_TIMEOUT,
            follow_redirects=True,
            headers=headers,
        )
    except Exception as exc:
        logger.warning("feed fetch failed for %s: %s", feed_url, exc)
        return FeedFetch(body=None, status_code=0, error=str(exc))

    if resp.status_code == 304:
        return FeedFetch(
            body=None,
            status_code=304,
            etag=resp.headers.get("etag") or etag,
            last_modified=resp.headers.get("last-modified") or last_modified,
            not_modified=True,
        )

    if resp.status_code >= 400:
        logger.warning("feed %s returned HTTP %d", feed_url, resp.status_code)
        return FeedFetch(
            body=None,
            status_code=resp.status_code,
            error=f"HTTP {resp.status_code}",
        )

    return FeedFetch(
        body=resp.content,
        status_code=resp.status_code,
        etag=resp.headers.get("etag"),
        last_modified=resp.headers.get("last-modified"),
    )


def _fetch_feed_bytes(feed_url: str) -> Optional[bytes]:
    """Backwards-compatible helper — calls fetch_feed and returns body only."""
    result = fetch_feed(feed_url)
    return result.body


def parse_feed_source(source: object, feed_url: str = "") -> Iterable[ParsedSermon]:
    """Yield ParsedSermon objects from a feedparser-compatible source.

    Accepts anything feedparser.parse() accepts: bytes, string path, or URL.
    Callers that already fetched bytes via fetch_feed() pass the body here
    to avoid a second HTTP round-trip.
    """
    try:
        parsed = feedparser.parse(source)
    except Exception as exc:  # pragma: no cover - feedparser is very forgiving
        logger.warning("feedparser crashed on %s: %s", feed_url or source, exc)
        return

    if parsed.bozo and not parsed.entries:
        logger.warning(
            "Feed %s failed to parse (%s) — skipping",
            feed_url or source,
            getattr(parsed, "bozo_exception", "unknown error"),
        )
        return

    for entry in parsed.entries:
        sermon = _entry_to_sermon(entry, feed_url)
        if sermon is not None:
            yield sermon


def parse_feed(feed_url: str) -> Iterable[ParsedSermon]:
    """Yield ParsedSermon objects from a single RSS feed URL or local path.

    Errors are logged and the feed is skipped (no entries yielded).
    Remote feeds are fetched via httpx with a hard timeout; local file
    paths are passed straight to feedparser (used by the test fixtures).
    """
    if feed_url.startswith(("http://", "https://")):
        body = _fetch_feed_bytes(feed_url)
        if body is None:
            return
        source: object = body
    else:
        source = feed_url

    yield from parse_feed_source(source, feed_url=feed_url)


def _entry_to_sermon(entry, feed_url: str) -> Optional[ParsedSermon]:
    """Parse one feedparser entry into a ParsedSermon, or None if untitled."""
    title = (getattr(entry, "title", "") or "").strip()
    if not title:
        return None

    published = _published_datetime(entry)
    sermon_date = published.date() if published else None
    raw_duration = (
        getattr(entry, "itunes_duration", None)
        or entry.get("itunes_duration") if isinstance(entry, dict) else None
    )
    if not raw_duration:
        raw_duration = getattr(entry, "duration", None)

    return ParsedSermon(
        title=title,
        guid=_extract_guid(entry, title, feed_url),
        author=(getattr(entry, "author", None) or getattr(entry, "itunes_author", None)),
        preacher=_preacher(entry),
        summary=getattr(entry, "summary", None) or getattr(entry, "subtitle", None),
        sermon_date=sermon_date,
        published_at=published,
        audio_url=_first_audio_enclosure(entry),
        duration_seconds=_parse_itunes_duration(raw_duration),
        source_link=getattr(entry, "link", None),
        series_name=_series_name(entry),
        episode_number=_episode_number(entry),
        image_url=_item_image_url(entry),
        keywords=_keywords(entry),
        transcript_url=_transcript_url(entry),
    )
