"""End-to-end ingestion pipeline: RSS → extract → store."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from typing import Iterable

from .. import db
from ..extract import bible, themes
from ..extract.geocode import Geocoder
from . import rss

logger = logging.getLogger(__name__)


@dataclass
class IngestStats:
    feeds_processed: int = 0
    sermons_added: int = 0
    bible_refs_added: int = 0
    themes_added: int = 0
    errors: int = 0


def _analysis_text(sermon: rss.ParsedSermon) -> str:
    return " ".join(filter(None, [sermon.title, sermon.summary]))


def ingest_church(
    conn: sqlite3.Connection, church: sqlite3.Row, stats: IngestStats
) -> None:
    if not church["rss_feed_url"]:
        return
    stats.feeds_processed += 1
    logger.info("Ingesting %s (%s)", church["name"], church["rss_feed_url"])
    try:
        parsed_sermons = list(rss.parse_feed(church["rss_feed_url"]))
    except Exception as exc:
        logger.exception("Feed parse failed for %s: %s", church["name"], exc)
        stats.errors += 1
        return

    for parsed in parsed_sermons:
        sermon_row = {
            "church_id": church["id"],
            "title": parsed.title,
            "author": parsed.author,
            "summary": parsed.summary,
            "sermon_date": parsed.sermon_date.isoformat() if parsed.sermon_date else None,
            "published_at": parsed.published_at.isoformat() if parsed.published_at else None,
            "audio_url": parsed.audio_url,
            "duration_seconds": parsed.duration_seconds,
            "guid": parsed.guid,
            "source_link": parsed.source_link,
        }
        try:
            with db.transaction(conn):
                sermon_id = db.insert_sermon(conn, sermon_row)
                if sermon_id is None:
                    continue  # duplicate GUID
                stats.sermons_added += 1
                text = _analysis_text(parsed)
                refs = [
                    {
                        "book": r.book,
                        "chapter": r.chapter,
                        "verse_start": r.verse_start,
                        "verse_end": r.verse_end,
                        "reference_text": r.reference_text,
                        "confidence": r.confidence,
                    }
                    for r in bible.extract(text)
                ]
                db.insert_bible_refs(conn, sermon_id, refs)
                stats.bible_refs_added += len(refs)

                theme_rows = [
                    {"theme": t.theme, "confidence": t.confidence}
                    for t in themes.extract(text)
                ]
                db.insert_themes(conn, sermon_id, theme_rows)
                stats.themes_added += len(theme_rows)
        except Exception as exc:
            logger.exception("Failed to store sermon %s: %s", parsed.title, exc)
            stats.errors += 1


def run_ingest(conn: sqlite3.Connection) -> IngestStats:
    stats = IngestStats()
    run_id = db.start_run(conn, command="ingest")
    conn.commit()
    try:
        churches = conn.execute(
            "SELECT * FROM churches WHERE rss_feed_url IS NOT NULL AND rss_feed_url != ''"
        ).fetchall()
        for church in churches:
            ingest_church(conn, church, stats)
    finally:
        db.finish_run(
            conn,
            run_id,
            feeds_processed=stats.feeds_processed,
            sermons_added=stats.sermons_added,
            errors=stats.errors,
            notes=f"bible_refs={stats.bible_refs_added}, themes={stats.themes_added}",
        )
        conn.commit()
    return stats


def geocode_churches(conn: sqlite3.Connection) -> int:
    """Populate lat/lon for churches missing them. Returns how many were updated."""
    geocoder = Geocoder()
    rows = conn.execute(
        "SELECT id, city, state, country FROM churches "
        "WHERE (lat IS NULL OR lon IS NULL) AND (city IS NOT NULL OR state IS NOT NULL)"
    ).fetchall()
    updated = 0
    for row in rows:
        result = geocoder.resolve(row["city"], row["state"], row["country"])
        if not result:
            continue
        lat, lon = result
        conn.execute(
            "UPDATE churches SET lat = ?, lon = ?, updated_at = datetime('now') WHERE id = ?",
            (lat, lon, row["id"]),
        )
        updated += 1
    conn.commit()
    return updated


def run_discover(conn: sqlite3.Connection, *, dry_run: bool = False) -> dict:
    """Scrape denominational directories, crawl for feeds, validate, upsert."""
    from ..discovery import crawler, directories, validators

    specs = directories.load_directory_specs()
    stats = {"directory_hits": 0, "candidate_feeds": 0, "validated": 0, "errors": 0}
    run_id = db.start_run(conn, command="discover")
    conn.commit()

    hits = directories.scrape_all(specs)
    stats["directory_hits"] = len(hits)

    for hit in hits:
        try:
            feeds = crawler.find_feeds_for_site(hit.church_url)
        except Exception as exc:
            logger.warning("crawl failed for %s: %s", hit.church_url, exc)
            stats["errors"] += 1
            continue

        for feed_url in feeds:
            stats["candidate_feeds"] += 1
            if dry_run:
                logger.info(
                    "[dry-run] candidate %s for %s (%s)",
                    feed_url,
                    hit.church_name,
                    hit.denomination,
                )
                continue
            db.record_feed_candidate(
                conn, feed_url, f"directory:{hit.denomination}", notes=hit.church_name
            )
            conn.commit()
            result = validators.validate_feed(feed_url)
            if not result.is_valid:
                conn.execute(
                    "UPDATE feed_candidates SET status = 'rejected', checked_at = datetime('now'), "
                    "notes = COALESCE(notes, '') || ' | ' || ? WHERE url = ?",
                    (result.reason or "invalid", feed_url),
                )
                conn.commit()
                continue
            stats["validated"] += 1
            church_id = db.upsert_church(
                conn,
                {
                    "name": hit.church_name,
                    "denomination": hit.denomination,
                    "website": hit.church_url,
                    "rss_feed_url": feed_url,
                    "country": "Australia",
                },
            )
            conn.execute(
                "UPDATE feed_candidates SET status = 'validated', checked_at = datetime('now') WHERE url = ?",
                (feed_url,),
            )
            conn.commit()
            logger.info("Validated new church feed: %s -> church_id=%s", feed_url, church_id)

    db.finish_run(
        conn,
        run_id,
        feeds_processed=stats["candidate_feeds"],
        sermons_added=0,
        errors=stats["errors"],
        notes=f"directory_hits={stats['directory_hits']}, validated={stats['validated']}",
    )
    conn.commit()
    return stats


def seed_from_file(conn: sqlite3.Connection, feeds_yaml: str) -> int:
    """Seed the churches table from a YAML feed list."""
    import yaml

    with open(feeds_yaml) as fh:
        entries = yaml.safe_load(fh) or []
    inserted = 0
    for entry in entries:
        db.upsert_church(conn, entry)
        inserted += 1
    conn.commit()
    return inserted
