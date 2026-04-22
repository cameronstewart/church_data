"""Backfill extended sermon metadata (preacher, series, episode, image, keywords,
transcript) for existing sermon rows.

Two sources are applied in order, and only NULL columns are filled:

    1. Re-parse each known RSS feed and copy across iTunes / Podcasting 2.0
       tags that were missing before the schema extension.
    2. Heuristic parsing of the sermon title for preacher/series/episode,
       used as a fallback when the feed itself doesn't carry the tag.

Usage:
    uv run python scripts/backfill_sermon_metadata.py
    uv run python scripts/backfill_sermon_metadata.py --no-fetch
    uv run python scripts/backfill_sermon_metadata.py --dry-run
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from collections import Counter
from pathlib import Path

# Ensure src is importable
_src = str(Path(__file__).resolve().parent.parent / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from church_data import db
from church_data.extract import title as title_parse
from church_data.ingest import rss
from church_data.ingest.rss import _looks_like_org

logger = logging.getLogger("backfill_sermon_metadata")


FEED_FIELDS = (
    "preacher",
    "series_name",
    "episode_number",
    "image_url",
    "keywords",
    "transcript_url",
)

TITLE_FIELDS = ("preacher", "series_name", "episode_number")


def _apply_updates(
    conn: sqlite3.Connection, sermon_id: int, updates: dict, dry_run: bool
) -> None:
    if not updates or dry_run:
        return
    sets = ", ".join(f"{k} = ?" for k in updates)
    conn.execute(
        f"UPDATE sermons SET {sets} WHERE id = ?",
        list(updates.values()) + [sermon_id],
    )


def cleanup_bad_values(conn: sqlite3.Connection, dry_run: bool) -> dict:
    """Clear series_name / preacher values that the previous, looser extractor
    accepted but the tightened one now rejects (bare-numeric seasons and
    organisation / channel names masquerading as preachers)."""
    stats = {"series_name_cleared": 0, "preacher_cleared": 0}

    # Bare-numeric series names.
    bad_series = conn.execute(
        "SELECT id FROM sermons WHERE series_name IS NOT NULL "
        "AND series_name GLOB '[0-9]*' AND series_name NOT GLOB '*[^0-9]*'"
    ).fetchall()
    stats["series_name_cleared"] = len(bad_series)
    if bad_series and not dry_run:
        conn.executemany(
            "UPDATE sermons SET series_name = NULL WHERE id = ?",
            [(r["id"],) for r in bad_series],
        )

    # Preachers that now fail the org-name filter.
    candidates = conn.execute(
        "SELECT id, preacher FROM sermons WHERE preacher IS NOT NULL"
    ).fetchall()
    bad_preacher_ids = [
        (r["id"],) for r in candidates if _looks_like_org(r["preacher"])
    ]
    stats["preacher_cleared"] = len(bad_preacher_ids)
    if bad_preacher_ids and not dry_run:
        conn.executemany(
            "UPDATE sermons SET preacher = NULL WHERE id = ?",
            bad_preacher_ids,
        )

    if not dry_run:
        conn.commit()
    return stats


def backfill_from_feeds(conn: sqlite3.Connection, dry_run: bool) -> dict:
    stats = {
        "feeds_parsed": 0,
        "feeds_failed": 0,
        "sermons_matched": 0,
        "sermons_updated": 0,
        "fields_updated": Counter(),
    }
    churches = conn.execute(
        "SELECT id, name, rss_feed_url FROM churches "
        "WHERE rss_feed_url IS NOT NULL AND rss_feed_url != ''"
    ).fetchall()

    for ch in churches:
        try:
            parsed_items = list(rss.parse_feed(ch["rss_feed_url"]))
        except Exception as exc:
            logger.warning("feed parse failed for %s: %s", ch["name"], exc)
            stats["feeds_failed"] += 1
            continue
        stats["feeds_parsed"] += 1

        for parsed in parsed_items:
            row = conn.execute(
                "SELECT id, preacher, series_name, episode_number, image_url, "
                "keywords, transcript_url FROM sermons WHERE guid = ?",
                (parsed.guid,),
            ).fetchone()
            if not row:
                continue
            stats["sermons_matched"] += 1

            updates: dict = {}
            for field in FEED_FIELDS:
                if row[field] is None:
                    new_val = getattr(parsed, field, None)
                    if new_val is not None:
                        updates[field] = new_val
            if updates:
                _apply_updates(conn, row["id"], updates, dry_run)
                stats["sermons_updated"] += 1
                for k in updates:
                    stats["fields_updated"][k] += 1
        if not dry_run:
            conn.commit()
    return stats


def backfill_from_titles(conn: sqlite3.Connection, dry_run: bool) -> dict:
    stats = {
        "sermons_scanned": 0,
        "sermons_updated": 0,
        "fields_updated": Counter(),
    }
    rows = conn.execute(
        "SELECT id, title, preacher, series_name, episode_number FROM sermons "
        "WHERE preacher IS NULL OR series_name IS NULL OR episode_number IS NULL"
    ).fetchall()

    for row in rows:
        stats["sermons_scanned"] += 1
        info = title_parse.parse_title(row["title"] or "")
        updates: dict = {}
        if row["preacher"] is None and info.preacher:
            updates["preacher"] = info.preacher
        if row["series_name"] is None and info.series_name:
            updates["series_name"] = info.series_name
        if row["episode_number"] is None and info.episode_number is not None:
            updates["episode_number"] = info.episode_number
        if updates:
            _apply_updates(conn, row["id"], updates, dry_run)
            stats["sermons_updated"] += 1
            for k in updates:
                stats["fields_updated"][k] += 1

    if not dry_run:
        conn.commit()
    return stats


def _print_stats(label: str, stats: dict) -> None:
    print(f"\n[{label}]")
    for k, v in stats.items():
        if isinstance(v, Counter):
            if v:
                print(f"  {k}:")
                for fk, fv in v.most_common():
                    print(f"    {fk:20s} {fv:>6}")
            else:
                print(f"  {k}: (none)")
        else:
            print(f"  {k}: {v}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="Skip the RSS re-parse step; only apply title-based heuristics.",
    )
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help="First pass: NULL out known-bad series/preacher values that the "
        "previous, looser extractor had accepted.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute stats without writing any UPDATE.",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    db.init_db()
    with db.connect() as conn:
        if args.cleanup:
            cleanup_stats = cleanup_bad_values(conn, args.dry_run)
            _print_stats("cleanup", cleanup_stats)
        if not args.no_fetch:
            feed_stats = backfill_from_feeds(conn, args.dry_run)
            _print_stats("feed re-parse", feed_stats)
        title_stats = backfill_from_titles(conn, args.dry_run)
        _print_stats("title heuristics", title_stats)

    if args.dry_run:
        print("\n(dry-run: no writes performed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
