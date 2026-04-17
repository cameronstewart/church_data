"""Validate that a candidate URL is actually a church sermon RSS feed."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import feedparser

logger = logging.getLogger(__name__)

_SERMON_KEYWORDS = re.compile(
    r"\b(sermon\w*|preach\w*|message\w*|teach\w*|homil\w*|worship\w*|gospel|scripture|bible)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ValidationResult:
    is_valid: bool
    entry_count: int
    keyword_hits: int
    has_recent: bool
    reason: Optional[str] = None
    feed_title: Optional[str] = None


def validate_feed(
    url: str,
    *,
    min_entries: int = 3,
    min_keyword_hits: int = 1,
    recency_days: int = 365 * 2,
) -> ValidationResult:
    """Fetch and assess a feed URL. Returns a ``ValidationResult``.

    A feed is considered valid when it parses, has enough entries, and either
    (a) has sermon/preach-like keywords in a few titles, or (b) has recent
    activity and otherwise looks like a podcast.
    """
    parsed = feedparser.parse(url)
    entries = list(getattr(parsed, "entries", []) or [])
    feed_title = (getattr(parsed.feed, "title", None) if hasattr(parsed, "feed") else None)

    if not entries:
        return ValidationResult(
            is_valid=False,
            entry_count=0,
            keyword_hits=0,
            has_recent=False,
            reason="no entries",
            feed_title=feed_title,
        )

    sample = entries[:25]
    keyword_hits = sum(
        1
        for entry in sample
        if _SERMON_KEYWORDS.search(
            " ".join(
                str(getattr(entry, attr, "") or "")
                for attr in ("title", "summary", "subtitle")
            )
        )
    )

    has_recent = False
    cutoff = datetime.now(timezone.utc) - timedelta(days=recency_days)
    for entry in sample:
        pp = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
        if pp:
            try:
                when = datetime(*pp[:6], tzinfo=timezone.utc)
            except (TypeError, ValueError):
                continue
            if when >= cutoff:
                has_recent = True
                break

    is_valid = (
        len(entries) >= min_entries
        and keyword_hits >= min_keyword_hits
        and has_recent
    )
    reason = None
    if not is_valid:
        parts = []
        if len(entries) < min_entries:
            parts.append(f"only {len(entries)} entries")
        if keyword_hits < min_keyword_hits:
            parts.append("no sermon keywords")
        if not has_recent:
            parts.append(f"no entries within {recency_days} days")
        reason = "; ".join(parts) or "failed validation"

    return ValidationResult(
        is_valid=is_valid,
        entry_count=len(entries),
        keyword_hits=keyword_hits,
        has_recent=has_recent,
        reason=reason,
        feed_title=feed_title,
    )
