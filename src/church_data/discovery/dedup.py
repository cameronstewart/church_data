"""Deduplicate church feeds by URL normalisation and name similarity.

Strategies:
1. URL normalisation -- strip tracking params, trailing slashes, follow redirects.
2. Name similarity -- fuzzy match on church names within the same city/state.
3. Feed-content fingerprinting -- same GUID list = same feed on different URLs.

Usage:
    from church_data.discovery.dedup import find_duplicates, merge_duplicates
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from difflib import SequenceMatcher
from urllib.parse import urlparse, urlunparse, parse_qs, urlencode

logger = logging.getLogger(__name__)


# Hosts whose query-string params carry feed identity (not tracking) and must
# survive normalisation. Without this carve-out every
# `youtube.com/feeds/videos.xml?channel_id=UCxxx` URL collapses to the same
# string and every YouTube channel looks like a duplicate of the first one.
_PRESERVE_PARAMS_BY_HOST: dict[str, frozenset[str]] = {
    "youtube.com": frozenset({"channel_id", "v", "list"}),
    "youtu.be": frozenset({"channel_id", "v", "list"}),
}


def normalise_url(url: str) -> str:
    """Normalise a feed URL for comparison.

    Returns ``""`` for empty or host-less input so NULL ``rss_feed_url``
    rows never collapse into a single group. ``urlunparse`` on a blank URL
    yields ``"https:"`` (truthy), which without this guard caused 21k
    metadata_only rows to be merged into one during bulk-import dedup.
    """
    if not url:
        return ""
    p = urlparse(url)
    host = p.hostname or ""
    if not host:
        return ""
    if host.startswith("www."):
        host = host[4:]
    strip_params = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "ref"}
    preserve = _PRESERVE_PARAMS_BY_HOST.get(host, frozenset())
    params = parse_qs(p.query, keep_blank_values=False)
    cleaned = {
        k: v for k, v in params.items()
        if k not in strip_params or k in preserve
    }
    query = urlencode(cleaned, doseq=True) if cleaned else ""
    path = p.path.rstrip("/") if p.path != "/" else "/"
    return urlunparse(("https", host, path, "", query, "")).lower()


def name_similarity(a: str, b: str) -> float:
    """Return 0-1 similarity score between two church names."""
    # Strip common suffixes for comparison
    noise = re.compile(
        r"\s*(podcast|sermons?|audio|weekly|sunday|church|the)\s*",
        re.IGNORECASE,
    )
    clean_a = noise.sub(" ", a).strip().lower()
    clean_b = noise.sub(" ", b).strip().lower()
    if not clean_a or not clean_b:
        return 0.0
    return SequenceMatcher(None, clean_a, clean_b).ratio()


@dataclass
class DuplicateGroup:
    """A group of church records that are likely the same entity."""
    canonical_id: int
    duplicate_ids: list[int]
    reason: str
    similarity: float


def find_url_duplicates(conn: sqlite3.Connection) -> list[DuplicateGroup]:
    """Find duplicates by normalised URL only (safe for automatic merge)."""
    rows = conn.execute(
        "SELECT id, name, rss_feed_url, city, state, feed_type, denomination "
        "FROM churches ORDER BY id"
    ).fetchall()

    groups: list[DuplicateGroup] = []
    url_map: dict[str, list[dict]] = {}
    for row in rows:
        norm = normalise_url(row["rss_feed_url"] or "")
        if norm:
            url_map.setdefault(norm, []).append(dict(row))

    for norm_url, churches in url_map.items():
        if len(churches) < 2:
            continue
        canonical = churches[0]
        dupes = [c["id"] for c in churches[1:]]
        groups.append(DuplicateGroup(
            canonical_id=canonical["id"],
            duplicate_ids=dupes,
            reason=f"same normalised URL: {norm_url}",
            similarity=1.0,
        ))

    return groups


def find_name_duplicates(
    conn: sqlite3.Connection,
    *,
    threshold: float = 0.92,
) -> list[DuplicateGroup]:
    """Find potential duplicates by name similarity (for review, not auto-merge)."""
    rows = conn.execute(
        "SELECT id, name, rss_feed_url, city, state, feed_type, denomination "
        "FROM churches ORDER BY id"
    ).fetchall()

    groups: list[DuplicateGroup] = []
    seen: set[int] = set()

    for i, a in enumerate(rows):
        if a["id"] in seen:
            continue
        for b in rows[i + 1:]:
            if b["id"] in seen:
                continue
            # Only compare within same state (or both unknown)
            if a["state"] and b["state"] and a["state"] != b["state"]:
                continue
            sim = name_similarity(a["name"], b["name"])
            if sim >= threshold:
                # Prefer the one with more metadata
                a_score = sum([
                    bool(a["denomination"]),
                    bool(a["city"]),
                    bool(a["state"]),
                    a["feed_type"] == "australian_church",
                ])
                b_score = sum([
                    bool(b["denomination"]),
                    bool(b["city"]),
                    bool(b["state"]),
                    b["feed_type"] == "australian_church",
                ])
                if a_score >= b_score:
                    canonical, dupe = a["id"], b["id"]
                else:
                    canonical, dupe = b["id"], a["id"]
                groups.append(DuplicateGroup(
                    canonical_id=canonical,
                    duplicate_ids=[dupe],
                    reason=f"name similarity ({sim:.0%}): '{a['name']}' vs '{b['name']}'",
                    similarity=sim,
                ))
                seen.add(dupe)

    return groups


def find_duplicates(
    conn: sqlite3.Connection,
    *,
    name_threshold: float = 0.92,
) -> list[DuplicateGroup]:
    """Find all duplicates (URL + name). URL dupes are safe to auto-merge."""
    return find_url_duplicates(conn) + find_name_duplicates(conn, threshold=name_threshold)


def merge_duplicates(
    conn: sqlite3.Connection,
    groups: list[DuplicateGroup],
    *,
    dry_run: bool = False,
) -> int:
    """Merge duplicate groups: reassign sermons and remove duplicate church records.

    Returns the number of duplicates removed.
    """
    removed = 0
    for group in groups:
        for dupe_id in group.duplicate_ids:
            if dry_run:
                logger.info(
                    "[dry-run] merge #%d into #%d (%s)",
                    dupe_id, group.canonical_id, group.reason,
                )
                removed += 1
                continue

            # Reassign sermons from duplicate to canonical
            conn.execute(
                "UPDATE OR IGNORE sermons SET church_id = ? WHERE church_id = ?",
                (group.canonical_id, dupe_id),
            )
            # Remove any sermons that became GUID conflicts after reassignment
            conn.execute(
                "DELETE FROM sermons WHERE church_id = ? AND id NOT IN "
                "(SELECT MIN(id) FROM sermons GROUP BY guid)",
                (dupe_id,),
            )
            # Delete the duplicate church record
            conn.execute("DELETE FROM churches WHERE id = ?", (dupe_id,))
            logger.info(
                "Merged #%d into #%d (%s)",
                dupe_id, group.canonical_id, group.reason,
            )
            removed += 1

    if not dry_run:
        conn.commit()
    return removed
