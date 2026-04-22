"""End-to-end ingestion pipeline: RSS → extract → store."""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass
from typing import Iterable, Optional
from urllib.parse import urlparse

from .. import db
from ..extract import bible, themes, title as title_parse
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
    conn: sqlite3.Connection,
    church: sqlite3.Row,
    stats: IngestStats,
    run_id: Optional[int] = None,
) -> None:
    if not church["rss_feed_url"]:
        return
    stats.feeds_processed += 1
    feed_url = church["rss_feed_url"]
    church_id = church["id"]
    logger.info("Ingesting %s (%s)", church["name"], feed_url)

    feed_log = {
        "run_id": run_id,
        "church_id": church_id,
        "feed_url": feed_url,
        "status": "pending",
        "sermons_found": 0,
        "sermons_added": 0,
        "bible_refs_added": 0,
        "themes_added": 0,
        "error_detail": None,
        "duration_ms": 0,
    }
    t0 = time.monotonic()

    # Pull conditional-GET hints from the churches row
    prior_etag = _get_col(church, "etag")
    prior_last_mod = _get_col(church, "last_modified")

    # Handle local file paths (used by tests) without HTTP
    if not feed_url.startswith(("http://", "https://")):
        try:
            parsed_sermons = list(rss.parse_feed(feed_url))
        except Exception as exc:
            logger.exception("Feed parse failed for %s: %s", church["name"], exc)
            stats.errors += 1
            feed_log["status"] = "parse_error"
            feed_log["error_detail"] = str(exc)[:500]
            feed_log["duration_ms"] = int((time.monotonic() - t0) * 1000)
            db.update_fetch_state(conn, church_id, status="parse_error")
            if run_id is not None:
                db.insert_feed_log(conn, feed_log)
                conn.commit()
            return
    else:
        fetch = rss.fetch_feed(feed_url, etag=prior_etag, last_modified=prior_last_mod)

        if fetch.not_modified:
            # Feed unchanged since our last fetch — no work needed.
            feed_log["status"] = "not_modified"
            feed_log["duration_ms"] = int((time.monotonic() - t0) * 1000)
            db.update_fetch_state(
                conn, church_id,
                status="success",  # 304 is a success from our perspective
                etag=fetch.etag,
                last_modified=fetch.last_modified,
            )
            if run_id is not None:
                db.insert_feed_log(conn, feed_log)
                conn.commit()
            logger.info("Feed unchanged (304) for %s", church["name"])
            return

        if fetch.body is None:
            feed_log["status"] = "error" if fetch.status_code == 0 else "http_error"
            feed_log["error_detail"] = (fetch.error or "no body")[:500]
            feed_log["duration_ms"] = int((time.monotonic() - t0) * 1000)
            db.update_fetch_state(conn, church_id, status=feed_log["status"])
            stats.errors += 1
            if run_id is not None:
                db.insert_feed_log(conn, feed_log)
                conn.commit()
            return

        try:
            parsed_sermons = list(rss.parse_feed_source(fetch.body, feed_url=feed_url))
        except Exception as exc:
            logger.exception("Feed parse failed for %s: %s", church["name"], exc)
            stats.errors += 1
            feed_log["status"] = "parse_error"
            feed_log["error_detail"] = str(exc)[:500]
            feed_log["duration_ms"] = int((time.monotonic() - t0) * 1000)
            db.update_fetch_state(
                conn, church_id,
                status="parse_error",
                etag=fetch.etag,
                last_modified=fetch.last_modified,
            )
            if run_id is not None:
                db.insert_feed_log(conn, feed_log)
                conn.commit()
            return

        # Store HTTP cache metadata even before counting sermons.
        fetch_etag = fetch.etag
        fetch_last_mod = fetch.last_modified

    feed_log["sermons_found"] = len(parsed_sermons)

    if not parsed_sermons:
        feed_log["status"] = "empty"
        feed_log["duration_ms"] = int((time.monotonic() - t0) * 1000)
        logger.info("No entries from %s", feed_url)
        if feed_url.startswith(("http://", "https://")):
            db.update_fetch_state(
                conn, church_id, status="empty",
                etag=fetch_etag, last_modified=fetch_last_mod,
            )
        else:
            db.update_fetch_state(conn, church_id, status="empty")
        if run_id is not None:
            db.insert_feed_log(conn, feed_log)
            conn.commit()
        return

    for parsed in parsed_sermons:
        # Feed-provided tags win; title-parsed fallbacks fill the gaps.
        title_info = title_parse.parse_title(parsed.title)
        sermon_row = {
            "church_id": church_id,
            "title": parsed.title,
            "author": parsed.author,
            "preacher": parsed.preacher or title_info.preacher,
            "summary": parsed.summary,
            "sermon_date": parsed.sermon_date.isoformat() if parsed.sermon_date else None,
            "published_at": parsed.published_at.isoformat() if parsed.published_at else None,
            "audio_url": parsed.audio_url,
            "duration_seconds": parsed.duration_seconds,
            "guid": parsed.guid,
            "source_link": parsed.source_link,
            "series_name": parsed.series_name or title_info.series_name,
            "episode_number": parsed.episode_number or title_info.episode_number,
            "image_url": parsed.image_url,
            "keywords": parsed.keywords,
            "transcript_url": parsed.transcript_url,
        }
        try:
            with db.transaction(conn):
                sermon_id = db.insert_sermon(conn, sermon_row)
                if sermon_id is None:
                    continue  # duplicate GUID
                stats.sermons_added += 1
                feed_log["sermons_added"] += 1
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
                feed_log["bible_refs_added"] += len(refs)

                theme_rows = [
                    {"theme": t.theme, "confidence": t.confidence}
                    for t in themes.extract(text)
                ]
                db.insert_themes(conn, sermon_id, theme_rows)
                stats.themes_added += len(theme_rows)
                feed_log["themes_added"] += len(theme_rows)
        except Exception as exc:
            logger.exception("Failed to store sermon %s: %s", parsed.title, exc)
            stats.errors += 1

    feed_log["status"] = "success" if feed_log["sermons_added"] > 0 else "no_new"
    feed_log["duration_ms"] = int((time.monotonic() - t0) * 1000)

    # Track the most recent sermon date we've seen for this feed.
    latest_date: Optional[str] = None
    for s in parsed_sermons:
        if s.sermon_date is not None:
            iso = s.sermon_date.isoformat()
            if latest_date is None or iso > latest_date:
                latest_date = iso

    if feed_url.startswith(("http://", "https://")):
        db.update_fetch_state(
            conn, church_id,
            status="success",
            last_sermon_date=latest_date,
            etag=fetch_etag,
            last_modified=fetch_last_mod,
        )
    else:
        db.update_fetch_state(
            conn, church_id,
            status="success",
            last_sermon_date=latest_date,
        )

    if run_id is not None:
        db.insert_feed_log(conn, feed_log)
        conn.commit()


def _get_col(row: sqlite3.Row, col: str) -> Optional[str]:
    """Safely read a column from a sqlite3.Row (KeyError on missing)."""
    try:
        return row[col]
    except (IndexError, KeyError):
        return None


@dataclass
class IngestFilter:
    """Filters controlling which churches to ingest."""
    feed_types: Optional[list[str]] = None  # None = default ['australian_church'], [] = all
    skip_recent_hours: float = 6.0  # Skip feeds with successful fetch newer than this
    never_fetched_only: bool = False
    stale_only: bool = False  # Only last_fetched_status != 'success'
    church_id: Optional[int] = None
    limit: Optional[int] = None


def select_feeds_to_ingest(
    conn: sqlite3.Connection,
    f: IngestFilter,
) -> list[sqlite3.Row]:
    """Return the churches that match the filter, in deterministic id order."""
    sql = ["SELECT * FROM churches WHERE rss_feed_url IS NOT NULL AND rss_feed_url != ''"]
    params: list = []

    # feed_type filter
    if f.church_id is not None:
        sql.append("AND id = ?")
        params.append(f.church_id)
    else:
        feed_types = f.feed_types
        if feed_types is None:
            feed_types = ["australian_church"]
        if feed_types:  # empty list = no filter
            placeholders = ",".join("?" * len(feed_types))
            sql.append(f"AND feed_type IN ({placeholders})")
            params.extend(feed_types)

    # recency: skip feeds fetched successfully in the last N hours
    if f.skip_recent_hours > 0 and f.church_id is None:
        sql.append(
            "AND NOT ("
            "  last_fetched_status = 'success' "
            "  AND last_fetched_at IS NOT NULL "
            "  AND last_fetched_at > datetime('now', ?)"
            ")"
        )
        params.append(f"-{f.skip_recent_hours} hours")

    if f.never_fetched_only:
        sql.append("AND last_fetched_at IS NULL")

    if f.stale_only:
        sql.append("AND (last_fetched_status IS NULL OR last_fetched_status != 'success')")

    sql.append("ORDER BY id")

    if f.limit is not None and f.limit > 0:
        sql.append("LIMIT ?")
        params.append(f.limit)

    query = " ".join(sql)
    return conn.execute(query, params).fetchall()


def run_ingest(
    conn: sqlite3.Connection,
    *,
    filter: Optional[IngestFilter] = None,
) -> IngestStats:
    """Run the ingest pipeline against the churches that match the filter."""
    f = filter or IngestFilter()
    stats = IngestStats()
    run_id = db.start_run(conn, command="ingest")
    conn.commit()
    try:
        churches = select_feeds_to_ingest(conn, f)
        logger.info("Ingest plan: %d feeds match filter", len(churches))
        for church in churches:
            ingest_church(conn, church, stats, run_id=run_id)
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


def run_find_feeds(conn: sqlite3.Connection, *, dry_run: bool = False) -> dict:
    """Search for new Australian church feeds via iTunes and curated lists."""
    from ..discovery import finder

    run_id = db.start_run(conn, command="find-feeds")
    conn.commit()

    validated, stats = finder.run_finder(max_itunes_queries=50)
    added = 0

    for f in validated:
        if dry_run:
            logger.info(
                "[dry-run] found %s (%s) via %s",
                f.church_name or "unknown",
                f.url,
                f.source,
            )
            continue

        db.record_feed_candidate(conn, f.url, f.source, notes=f.church_name)
        church_data = {
            "name": f.church_name or urlparse(f.url).netloc,
            "denomination": f.denomination,
            "website": None,
            "rss_feed_url": f.url,
            "city": f.city,
            "state": f.state,
            "country": f.country,
        }
        db.upsert_church(conn, church_data)
        conn.commit()
        added += 1

    # Deduplicate after adding new feeds
    dupes_removed = 0
    if not dry_run:
        from ..discovery import dedup

        # Only auto-merge URL duplicates (safe). Name matches need review.
        groups = dedup.find_url_duplicates(conn)
        if groups:
            dupes_removed = dedup.merge_duplicates(conn, groups)
            logger.info("Dedup: merged %d URL-duplicate records", dupes_removed)

    result = {
        "itunes_searched": stats.itunes_searched,
        "itunes_found": stats.itunes_found,
        "known_probed": stats.known_probed,
        "known_valid": stats.known_valid,
        "total_validated": stats.total_validated,
        "total_rejected": stats.total_rejected,
        "churches_added": added,
        "dupes_removed": dupes_removed,
        "errors": stats.errors,
    }

    db.finish_run(
        conn,
        run_id,
        feeds_processed=stats.total_validated + stats.total_rejected,
        sermons_added=0,
        errors=stats.errors,
        notes=f"validated={stats.total_validated}, rejected={stats.total_rejected}, added={added}",
    )
    conn.commit()
    return result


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
