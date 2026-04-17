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

logger = logging.getLogger(__name__)


@dataclass
class ParsedSermon:
    title: str
    guid: str
    author: Optional[str] = None
    summary: Optional[str] = None
    sermon_date: Optional[date] = None
    published_at: Optional[datetime] = None
    audio_url: Optional[str] = None
    duration_seconds: Optional[int] = None
    source_link: Optional[str] = None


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
    return None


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


def parse_feed(feed_url: str) -> Iterable[ParsedSermon]:
    """Yield ParsedSermon objects from a single RSS feed URL.

    Errors are logged and the feed is skipped (no entries yielded).
    """
    try:
        parsed = feedparser.parse(feed_url)
    except Exception as exc:  # pragma: no cover - feedparser is very forgiving
        logger.warning("feedparser crashed on %s: %s", feed_url, exc)
        return

    if parsed.bozo and not parsed.entries:
        logger.warning(
            "Feed %s failed to parse (%s) — skipping",
            feed_url,
            getattr(parsed, "bozo_exception", "unknown error"),
        )
        return

    for entry in parsed.entries:
        title = (getattr(entry, "title", "") or "").strip()
        if not title:
            continue

        published = _published_datetime(entry)
        sermon_date = published.date() if published else None
        raw_duration = (
            getattr(entry, "itunes_duration", None)
            or entry.get("itunes_duration") if isinstance(entry, dict) else None
        )
        if not raw_duration:
            raw_duration = getattr(entry, "duration", None)

        yield ParsedSermon(
            title=title,
            guid=_extract_guid(entry, title, feed_url),
            author=(getattr(entry, "author", None) or getattr(entry, "itunes_author", None)),
            summary=getattr(entry, "summary", None) or getattr(entry, "subtitle", None),
            sermon_date=sermon_date,
            published_at=published,
            audio_url=_first_audio_enclosure(entry),
            duration_seconds=_parse_itunes_duration(raw_duration),
            source_link=getattr(entry, "link", None),
        )
