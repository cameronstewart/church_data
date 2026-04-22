"""Classify churches with ``feed_type='unknown'`` into concrete categories.

Workstream 1 of the expansion plan: 296 feed rows were discovered through
earlier iTunes / directory runs but never classified. The heuristic pass
below promotes the obvious Australian-church rows, rejects clear
non-Australian and non-Christian podcasts, and leaves the ambiguous tail
flagged (with ``triage_notes``) for manual review.

Pure-heuristic mode uses only the row contents already in the DB (host,
name, stored status). ``--revalidate`` re-fetches the feed and classifies
from entry titles via :func:`discovery.validators.validate_feed`.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

from . import validators

logger = logging.getLogger(__name__)

_AU_TLDS: tuple[str, ...] = (
    ".org.au",
    ".com.au",
    ".net.au",
    ".asn.au",
    ".edu.au",
    ".id.au",
    ".gov.au",
)

# Geographic tokens that localise a church to Australia. Lowercased.
_AU_TOKENS: frozenset[str] = frozenset({
    "australia", "australian",
    "sydney", "newcastle", "wollongong", "parramatta", "central coast",
    "melbourne", "geelong", "ballarat", "bendigo",
    "brisbane", "gold coast", "sunshine coast", "townsville", "cairns", "toowoomba",
    "perth", "fremantle", "mandurah", "bunbury",
    "adelaide",
    "hobart", "launceston",
    "darwin",
    "canberra",
    "nsw", "vic", "qld", "wa", "sa", "tas", "nt", "act",
    "queensland", "victoria", "tasmania",
    "new south wales", "western australia", "south australia",
    "northern territory", "australian capital territory",
})

# Non-Australian country and place tokens that disqualify a feed when no
# AU signal exists. Includes a representative set of US state names and
# major overseas cities — not exhaustive, but covers the feeds most likely
# to be swept up by iTunes searches with "church" in them.
_NON_AU_TOKENS: frozenset[str] = frozenset({
    "usa", "united states", "america", "american",
    "uk", "united kingdom", "britain", "british", "england", "english",
    "scotland", "scottish", "wales", "welsh", "ireland", "irish",
    "canada", "canadian",
    "new zealand", "kiwi", "auckland", "wellington", "christchurch",
    "india", "indian", "philippines", "filipino",
    "south africa", "african",
    "singapore", "malaysia", "hong kong",
    # US state names (lower-cased word matches).
    "texas", "california", "florida", "georgia", "virginia", "michigan",
    "illinois", "ohio", "pennsylvania", "arizona", "colorado", "oregon",
    "washington", "minnesota", "wisconsin", "missouri", "indiana", "kentucky",
    "tennessee", "alabama", "mississippi", "louisiana", "arkansas", "oklahoma",
    "kansas", "nebraska", "iowa", "utah", "nevada", "idaho", "montana",
    "wyoming", "north carolina", "south carolina", "north dakota", "south dakota",
    "new jersey", "new mexico", "new hampshire", "new york", "rhode island",
    "connecticut", "massachusetts", "maine", "vermont", "maryland", "delaware",
    # Major US/Canadian cities (a small but high-signal subset).
    "chicago", "houston", "dallas", "los angeles", "san francisco", "seattle",
    "boston", "miami", "atlanta", "denver", "phoenix", "portland",
    "toronto", "vancouver", "montreal", "calgary", "edmonton", "ottawa",
})

_NON_AU_TLDS: tuple[str, ...] = (
    ".org.uk", ".co.uk", ".co.nz", ".org.nz",
    ".co.za", ".us", ".ca",
)

# Strict non-Christian signal (rare in our unknown pool — we tag conservatively).
_NON_CHRISTIAN = re.compile(
    r"\b(islam|muslim|mosque|quran|hindu|buddhist|buddhism|jewish|judaism|synagogue"
    r"|atheist|agnostic|sceptic|secular)\b",
    re.IGNORECASE,
)


@dataclass
class TriageStats:
    """Counters from a triage run."""
    inspected: int = 0
    promoted_australian_church: int = 0
    reclassified_non_australian: int = 0
    reclassified_podcast: int = 0
    reclassified_non_christian: int = 0
    left_unknown: int = 0
    errors: int = 0
    revalidated: int = 0
    notes: list[str] = field(default_factory=list)


@dataclass
class Classification:
    """Outcome for a single row."""
    feed_type: str  # australian_church | non_australian | podcast | non_christian | unknown
    notes: str  # rationale trail, stored in churches.triage_notes


def _text(*parts: Optional[str]) -> str:
    return " ".join(p for p in parts if p).lower()


def _host(url: Optional[str]) -> str:
    if not url:
        return ""
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _has_au_tld(host: str) -> bool:
    return any(host.endswith(tld) for tld in _AU_TLDS)


def _has_non_au_tld(host: str) -> bool:
    return any(host.endswith(tld) for tld in _NON_AU_TLDS)


def _contains_any(haystack: str, needles: frozenset[str]) -> bool:
    return any(needle in haystack for needle in needles)


def classify_row(row: dict) -> Classification:
    """Apply the rule-first classifier to a church row.

    Inputs the function reads:
      - ``name`` (required)
      - ``website``, ``rss_feed_url`` (optional — at least one typically present)
      - ``revalidation`` (optional dict from a ``validate_feed`` re-fetch, with
        keys ``feed_title``, ``keyword_hits``, ``is_valid``, ``reason``)

    Returns a :class:`Classification` with the target ``feed_type`` and a
    short rationale for ``churches.triage_notes``.
    """
    name = str(row.get("name") or "").strip()
    website = row.get("website")
    feed_url = row.get("rss_feed_url")
    reval = row.get("revalidation") or {}
    feed_title = str(reval.get("feed_title") or "").strip()

    text_blob = _text(name, feed_title, website, feed_url)

    website_host = _host(website)
    feed_host = _host(feed_url)
    hosts = tuple(h for h in (website_host, feed_host) if h)

    au_tld = any(_has_au_tld(h) for h in hosts)
    non_au_tld = any(_has_non_au_tld(h) for h in hosts) and not au_tld
    au_token = _contains_any(text_blob, _AU_TOKENS)
    non_au_token = _contains_any(text_blob, _NON_AU_TOKENS) and not au_token
    church_hit = bool(validators._CHURCH_CHANNEL.search(text_blob))
    sermon_hit = bool(validators._SERMON_KEYWORDS.search(text_blob))
    bible_hit = bool(validators._BIBLE_BOOKS.search(text_blob))
    non_christian_hit = bool(_NON_CHRISTIAN.search(text_blob))

    reasons: list[str] = []
    if au_tld:
        reasons.append("au-tld")
    if au_token:
        reasons.append("au-token")
    if non_au_tld:
        reasons.append("non-au-tld")
    if non_au_token:
        reasons.append("non-au-token")
    if church_hit:
        reasons.append("church-kw")
    if sermon_hit:
        reasons.append("sermon-kw")
    if bible_hit:
        reasons.append("bible-kw")
    if non_christian_hit:
        reasons.append("non-christian-kw")

    # Revalidation evidence.
    reval_keyword_hits = int(reval.get("keyword_hits") or 0)
    reval_is_valid = bool(reval.get("is_valid"))
    if reval:
        reasons.append(
            f"reval(valid={reval_is_valid},hits={reval_keyword_hits})"
        )

    notes = ",".join(reasons) if reasons else "no-signals"

    # Non-Christian trumps all (rare).
    if non_christian_hit and not church_hit and not bible_hit:
        return Classification("non_christian", notes)

    au_signal = au_tld or au_token
    non_au_signal = (non_au_tld or non_au_token) and not au_signal
    christian_signal = (
        church_hit
        or bible_hit
        or sermon_hit
        or reval_is_valid
        or reval_keyword_hits > 0
    )

    if au_signal and christian_signal:
        return Classification("australian_church", notes)

    if non_au_signal and christian_signal:
        return Classification("non_australian", notes)

    # Christian content but no geographic signal -> leave as podcast
    # (likely generic Christian podcast, not an identifiable Australian church).
    if christian_signal and not au_signal and not non_au_signal:
        return Classification("podcast", notes + ",no-geo")

    # No Christian signal at all -> podcast (secular feed swept up by earlier
    # keyword searches).
    if not christian_signal and (non_au_signal or not au_signal):
        return Classification("podcast", notes)

    # AU signal but no Christian content — keep as unknown for manual review;
    # the church page may have had 'parish' stripped by a feed title truncation.
    return Classification("unknown", notes)


def _revalidate(url: str) -> dict:
    """Fetch a feed and summarise it for classification."""
    if not url or not url.startswith(("http://", "https://")):
        return {}
    try:
        result = validators.validate_feed(url)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("revalidate failed for %s: %s", url, exc)
        return {"error": str(exc)}
    return {
        "feed_title": result.feed_title,
        "keyword_hits": result.keyword_hits,
        "is_valid": result.is_valid,
        "reason": result.reason,
    }


def run_triage(
    conn: sqlite3.Connection,
    *,
    revalidate: bool = False,
    limit: Optional[int] = None,
    dry_run: bool = False,
) -> TriageStats:
    """Classify all churches currently at ``feed_type='unknown'``.

    Writes the classification into ``feed_type`` and a short rationale into
    ``triage_notes`` unless ``dry_run`` is set.
    """
    stats = TriageStats()

    query = "SELECT id, name, website, rss_feed_url FROM churches WHERE feed_type = 'unknown'"
    if limit:
        query += f" LIMIT {int(limit)}"
    rows = conn.execute(query).fetchall()

    for row in rows:
        stats.inspected += 1
        data = {
            "name": row["name"],
            "website": row["website"],
            "rss_feed_url": row["rss_feed_url"],
        }
        if revalidate:
            data["revalidation"] = _revalidate(row["rss_feed_url"])
            stats.revalidated += 1

        try:
            outcome = classify_row(data)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("classify failed for church #%s: %s", row["id"], exc)
            stats.errors += 1
            continue

        if outcome.feed_type == "australian_church":
            stats.promoted_australian_church += 1
        elif outcome.feed_type == "non_australian":
            stats.reclassified_non_australian += 1
        elif outcome.feed_type == "podcast":
            stats.reclassified_podcast += 1
        elif outcome.feed_type == "non_christian":
            stats.reclassified_non_christian += 1
        else:
            stats.left_unknown += 1

        if dry_run:
            continue

        conn.execute(
            """UPDATE churches
                  SET feed_type = ?,
                      triage_notes = ?,
                      updated_at = datetime('now')
                WHERE id = ?""",
            (outcome.feed_type, outcome.notes, row["id"]),
        )

    if not dry_run:
        conn.commit()
    return stats
