"""Build a consolidated per-domain summary JSON.

Pulls from every table / disk artifact we've populated for a domain:

  - ``churches`` row (name, denomination, state, city, ABN, postcode, feed_type)
  - ``site_crawls`` row (pages crawled, categories, duration, had_sitemap)
  - ``site_dns`` row (hosting fingerprint, email provider, CNAME, records)
  - ``site_extracts`` row (link / word counts, kind rollups)
  - ``data/webs/raw/{domain}/crawl.json`` (latest crawl run metadata)

Writes to ``data/webs/processed/{domain}/summary.json`` so a single JSON
file answers "what do we know about this church's web presence?" without
touching the database.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


def _row_to_dict(row) -> Optional[dict]:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def _load_crawl_json(raw_domain_dir: Path) -> Optional[dict]:
    crawl_json = raw_domain_dir / "crawl.json"
    if not crawl_json.exists():
        return None
    try:
        return json.loads(crawl_json.read_text(encoding="utf-8"))
    except Exception:
        return None


def build_domain_summary(
    conn: sqlite3.Connection,
    domain: str,
    *,
    raw_domain_dir: Path,
) -> dict:
    """Assemble the summary dict for one domain.

    Lookups prefer exact website match; fall back to hostname match so
    churches stored as ``https://www.cch.net.au`` match disk folder
    ``cch.net.au``. Missing tables or missing rows return ``None`` blocks.
    """
    # --- churches row ---
    church = conn.execute(
        "SELECT id, name, legal_name, denomination, website, city, state, "
        "       country, postcode, abn, feed_type, rss_feed_url, lat, lon, "
        "       last_fetched_at, last_fetched_status, last_sermon_date "
        "FROM churches "
        "WHERE website LIKE ? OR website LIKE ? OR website LIKE ? "
        "ORDER BY id LIMIT 1",
        (f"%{domain}%", f"http://{domain}%", f"https://{domain}%"),
    ).fetchone()
    church_dict = _row_to_dict(church)

    # --- site_crawls row ---
    site_crawl = conn.execute(
        "SELECT status, output_dir, pages_crawled, pages_failed, "
        "       bytes_written, had_sitemap, duration_s, "
        "       sermons_pages, beliefs_pages, governance_pages, "
        "       staff_pages, about_pages, "
        "       first_crawled_at, last_crawled_at, last_attempt_at, error_detail "
        "FROM site_crawls "
        "WHERE website LIKE ? OR website LIKE ? "
        "ORDER BY last_crawled_at DESC LIMIT 1",
        (f"%{domain}%", f"%{domain}/%"),
    ).fetchone()
    crawl_dict = _row_to_dict(site_crawl)

    # --- site_dns row ---
    dns_row = conn.execute(
        "SELECT host, a_records, aaaa_records, mx_records, ns_records, "
        "       txt_records, cname_www, email_provider, hosting_fingerprint, "
        "       probed_at, error_detail "
        "FROM site_dns "
        "WHERE website LIKE ? OR host = ? "
        "ORDER BY probed_at DESC LIMIT 1",
        (f"%{domain}%", domain),
    ).fetchone()
    dns_dict = _row_to_dict(dns_row)

    # --- site_extracts row ---
    extract_row = conn.execute(
        "SELECT n_pages, n_words, n_links, n_internal, n_external, "
        "       n_emails, n_phones, n_socials, n_youtube_links, "
        "       n_podcast_links, n_rss_links, n_pdf_links, n_nav_items, "
        "       extracted_at "
        "FROM site_extracts "
        "WHERE domain = ? OR website LIKE ? "
        "ORDER BY extracted_at DESC LIMIT 1",
        (domain, f"%{domain}%"),
    ).fetchone()
    extract_dict = _row_to_dict(extract_row)

    # --- latest crawl.json on disk (authoritative for feeds_found +
    #     provenance counts that aren't in site_crawls) ---
    crawl_json = _load_crawl_json(raw_domain_dir)

    feeds_found: list[str] = []
    provenance: dict = {}
    if crawl_json:
        feeds_found = crawl_json.get("feeds_found", []) or []
        provenance = crawl_json.get("provenance", {}) or {}

    return {
        "domain": domain,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "church": church_dict,
        "dns": dns_dict,
        "crawl": crawl_dict,
        "extract": extract_dict,
        "feeds": {
            "rss_feed_url": (church_dict or {}).get("rss_feed_url"),
            "feed_type": (church_dict or {}).get("feed_type"),
            "feeds_found_during_crawl": feeds_found,
        },
        "provenance": provenance,
    }


def write_domain_summary(
    conn: sqlite3.Connection,
    domain: str,
    *,
    raw_domain_dir: Path,
    processed_domain_dir: Path,
) -> Path:
    """Build and persist ``summary.json`` for one domain.

    Returns the path to the written file. Caller is responsible for the
    directory existing (the extract pipeline creates it already).
    """
    summary = build_domain_summary(conn, domain, raw_domain_dir=raw_domain_dir)
    processed_domain_dir.mkdir(parents=True, exist_ok=True)
    path = processed_domain_dir / "summary.json"
    path.write_text(
        json.dumps(summary, indent=2, default=str), encoding="utf-8",
    )
    return path
