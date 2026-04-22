"""SQLite schema and connection helpers."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from . import config

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS churches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    legal_name TEXT,
    denomination TEXT,
    website TEXT,
    rss_feed_url TEXT UNIQUE,
    city TEXT,
    state TEXT,
    country TEXT DEFAULT 'Australia',
    postcode TEXT,
    abn TEXT,
    lat REAL,
    lon REAL,
    feed_type TEXT DEFAULT 'unknown',
    last_fetched_at TEXT,
    last_fetched_status TEXT,
    last_sermon_date TEXT,
    etag TEXT,
    last_modified TEXT,
    triage_notes TEXT,
    import_source TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_churches_feed_type ON churches(feed_type);
CREATE INDEX IF NOT EXISTS idx_churches_last_fetched ON churches(last_fetched_at);
CREATE INDEX IF NOT EXISTS idx_churches_abn ON churches(abn);
CREATE INDEX IF NOT EXISTS idx_churches_postcode ON churches(postcode);

CREATE TABLE IF NOT EXISTS sermons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    church_id INTEGER NOT NULL REFERENCES churches(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    author TEXT,
    preacher TEXT,
    summary TEXT,
    sermon_date TEXT,
    published_at TEXT,
    audio_url TEXT,
    duration_seconds INTEGER,
    guid TEXT NOT NULL UNIQUE,
    source_link TEXT,
    series_name TEXT,
    episode_number INTEGER,
    image_url TEXT,
    keywords TEXT,
    transcript_url TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_sermons_date ON sermons(sermon_date);
CREATE INDEX IF NOT EXISTS idx_sermons_church ON sermons(church_id);
CREATE INDEX IF NOT EXISTS idx_sermons_preacher ON sermons(preacher);
CREATE INDEX IF NOT EXISTS idx_sermons_series ON sermons(series_name);

CREATE TABLE IF NOT EXISTS bible_references (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sermon_id INTEGER NOT NULL REFERENCES sermons(id) ON DELETE CASCADE,
    book TEXT NOT NULL,
    chapter INTEGER NOT NULL,
    verse_start INTEGER,
    verse_end INTEGER,
    reference_text TEXT,
    confidence REAL DEFAULT 1.0
);

CREATE INDEX IF NOT EXISTS idx_bible_book_chapter ON bible_references(book, chapter);
CREATE INDEX IF NOT EXISTS idx_bible_sermon ON bible_references(sermon_id);

CREATE TABLE IF NOT EXISTS themes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sermon_id INTEGER NOT NULL REFERENCES sermons(id) ON DELETE CASCADE,
    theme TEXT NOT NULL,
    confidence REAL DEFAULT 1.0
);

CREATE INDEX IF NOT EXISTS idx_themes_theme ON themes(theme);
CREATE INDEX IF NOT EXISTS idx_themes_sermon ON themes(sermon_id);

CREATE TABLE IF NOT EXISTS feed_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    notes TEXT,
    found_at TEXT DEFAULT (datetime('now')),
    checked_at TEXT
);

CREATE TABLE IF NOT EXISTS feed_ingest_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES ingestion_runs(id) ON DELETE CASCADE,
    church_id INTEGER NOT NULL REFERENCES churches(id) ON DELETE CASCADE,
    feed_url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- success | parse_error | timeout | empty | error
    sermons_found INTEGER DEFAULT 0,
    sermons_added INTEGER DEFAULT 0,
    bible_refs_added INTEGER DEFAULT 0,
    themes_added INTEGER DEFAULT 0,
    error_detail TEXT,
    duration_ms INTEGER,
    attempted_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_feed_log_run ON feed_ingest_log(run_id);
CREATE INDEX IF NOT EXISTS idx_feed_log_church ON feed_ingest_log(church_id);
CREATE INDEX IF NOT EXISTS idx_feed_log_status ON feed_ingest_log(status);

CREATE TABLE IF NOT EXISTS ingestion_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    feeds_processed INTEGER DEFAULT 0,
    sermons_added INTEGER DEFAULT 0,
    errors INTEGER DEFAULT 0,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS crawl_state (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    directory_url TEXT NOT NULL,
    denomination TEXT,
    state TEXT,
    church_url TEXT NOT NULL,
    church_name TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    -- status: pending | feeds_found | no_feeds | error | skipped
    feed_urls TEXT,  -- JSON array of discovered feed URLs
    error_detail TEXT,
    discovered_at TEXT DEFAULT (datetime('now')),
    processed_at TEXT,
    UNIQUE(directory_url, church_url)
);

CREATE INDEX IF NOT EXISTS idx_crawl_state_status ON crawl_state(status);
CREATE INDEX IF NOT EXISTS idx_crawl_state_directory ON crawl_state(directory_url);

CREATE TABLE IF NOT EXISTS site_crawls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    website TEXT NOT NULL UNIQUE,      -- normalised church website (scheme + host + path)
    church_id INTEGER,                 -- FK-ish to churches(id); nullable (site may predate row)
    status TEXT NOT NULL DEFAULT 'pending',
    -- status: pending | success | partial | no_pages | error | skipped
    output_dir TEXT,                   -- path under --out where markdown landed
    pages_crawled INTEGER DEFAULT 0,
    pages_failed INTEGER DEFAULT 0,
    bytes_written INTEGER DEFAULT 0,
    had_sitemap INTEGER,               -- 0/1
    duration_s REAL,
    error_detail TEXT,
    -- Per-category page counts populated by the focused-crawl pipeline.
    sermons_pages INTEGER DEFAULT 0,
    beliefs_pages INTEGER DEFAULT 0,
    governance_pages INTEGER DEFAULT 0,
    staff_pages INTEGER DEFAULT 0,
    about_pages INTEGER DEFAULT 0,
    first_crawled_at TEXT,
    last_crawled_at TEXT,
    last_attempt_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_site_crawls_status ON site_crawls(status);
CREATE INDEX IF NOT EXISTS idx_site_crawls_last_crawled ON site_crawls(last_crawled_at);

-- DNS probe results, one row per normalised website. Populated by
-- ``church-data probe-dns``. ``records_json`` is a dict serialised to JSON
-- with keys: a, aaaa, mx, ns, txt, cname_www -- each mapping to a list of
-- strings as returned by dnspython.
CREATE TABLE IF NOT EXISTS site_dns (
    website TEXT NOT NULL PRIMARY KEY,
    church_id INTEGER,
    host TEXT NOT NULL,
    a_records TEXT,              -- comma-separated IPv4s
    aaaa_records TEXT,           -- comma-separated IPv6s
    mx_records TEXT,             -- comma-separated priority:host pairs
    ns_records TEXT,
    txt_records TEXT,            -- newline-separated (TXT may contain commas)
    cname_www TEXT,              -- canonical www CNAME if any
    email_provider TEXT,         -- google|microsoft|zoho|proofpoint|... derived
    hosting_fingerprint TEXT,    -- squarespace|wix|wordpress|subsplash|... derived
    error_detail TEXT,
    probed_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_site_dns_church ON site_dns(church_id);
CREATE INDEX IF NOT EXISTS idx_site_dns_hosting ON site_dns(hosting_fingerprint);
CREATE INDEX IF NOT EXISTS idx_site_dns_email ON site_dns(email_provider);

-- Post-processing summary per crawled domain. Populated by
-- ``church-data extract-sites``. Raw crawl output stays pristine;
-- derived artifacts live under ``data/webs/{domain}/extracts/``.
CREATE TABLE IF NOT EXISTS site_extracts (
    website TEXT NOT NULL PRIMARY KEY,
    church_id INTEGER,
    domain TEXT NOT NULL,
    n_pages INTEGER DEFAULT 0,
    n_words INTEGER DEFAULT 0,        -- total body-text word count across pages
    n_links INTEGER DEFAULT 0,
    n_internal INTEGER DEFAULT 0,
    n_external INTEGER DEFAULT 0,
    n_emails INTEGER DEFAULT 0,
    n_phones INTEGER DEFAULT 0,
    n_socials INTEGER DEFAULT 0,       -- facebook/instagram/twitter/tiktok/linkedin
    n_youtube_links INTEGER DEFAULT 0,
    n_podcast_links INTEGER DEFAULT 0, -- podbean/buzzsprout/subsplash/anchor/...
    n_rss_links INTEGER DEFAULT 0,     -- /feed, /rss, .xml, podcast.xml
    n_pdf_links INTEGER DEFAULT 0,
    n_nav_items INTEGER DEFAULT 0,
    extracted_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_site_extracts_church ON site_extracts(church_id);
CREATE INDEX IF NOT EXISTS idx_site_extracts_extracted_at ON site_extracts(extracted_at);

-- One row per (domain, kind, target) — deduped catalogue of every outbound
-- YouTube / podcast / feed / social link found on a church's site, ready
-- for manual review before promotion to the canonical feeds/channels
-- tables. ``status`` is preserved across re-extracts so curation effort
-- isn't lost when the extract pipeline reruns.
CREATE TABLE IF NOT EXISTS site_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    church_id INTEGER REFERENCES churches(id) ON DELETE SET NULL,
    domain TEXT NOT NULL,                -- source domain (www-stripped)
    kind TEXT NOT NULL,                  -- youtube | podcast | rss | social
    target TEXT NOT NULL,                -- the full outbound URL
    host TEXT,                           -- www-stripped hostname of target
    label TEXT,                          -- anchor text / iframe title
    category TEXT,                       -- source page's category bucket
    source_page TEXT,                    -- URL of one page linking here
    source_count INTEGER DEFAULT 1,      -- pages on this domain linking here
    first_seen_at TEXT DEFAULT (datetime('now')),
    last_seen_at TEXT DEFAULT (datetime('now')),
    status TEXT DEFAULT 'discovered',    -- discovered | accepted | rejected | imported
    notes TEXT,
    resolved_feed_url TEXT,              -- Atom feed for YouTube channels, RSS for Apple Podcasts
    resolved_at TEXT,
    resolve_status TEXT,                 -- ok | unresolvable | error | skipped
    resolve_error TEXT,
    UNIQUE(domain, kind, target)
);

CREATE INDEX IF NOT EXISTS idx_site_links_church ON site_links(church_id);
CREATE INDEX IF NOT EXISTS idx_site_links_kind ON site_links(kind);
CREATE INDEX IF NOT EXISTS idx_site_links_status ON site_links(status);
CREATE INDEX IF NOT EXISTS idx_site_links_host ON site_links(host);

CREATE TABLE IF NOT EXISTS acnc_ais (
    abn TEXT NOT NULL,
    ais_year INTEGER NOT NULL,
    charity_size TEXT,
    reporting_period_start TEXT,
    reporting_period_end TEXT,
    total_gross_income REAL,
    total_revenue REAL,
    donations_and_bequests REAL,
    government_grants REAL,
    total_expenses REAL,
    employee_expenses REAL,
    net_assets_liabilities REAL,
    staff_full_time INTEGER,
    staff_part_time INTEGER,
    staff_casual INTEGER,
    staff_volunteers INTEGER,
    operates_act INTEGER,
    operates_nsw INTEGER,
    operates_nt INTEGER,
    operates_qld INTEGER,
    operates_sa INTEGER,
    operates_tas INTEGER,
    operates_vic INTEGER,
    operates_wa INTEGER,
    main_activity TEXT,
    financial_report_type TEXT,
    loaded_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (abn, ais_year)
);

CREATE INDEX IF NOT EXISTS idx_acnc_ais_abn ON acnc_ais(abn);
CREATE INDEX IF NOT EXISTS idx_acnc_ais_year ON acnc_ais(ais_year);

CREATE TABLE IF NOT EXISTS acnc_ais_programs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    abn TEXT NOT NULL,
    ais_year INTEGER NOT NULL,
    program_name TEXT,
    classification TEXT,
    beneficiaries TEXT,
    countries TEXT,
    UNIQUE (abn, ais_year, program_name)
);

CREATE INDEX IF NOT EXISTS idx_acnc_ais_programs_abn ON acnc_ais_programs(abn);

CREATE TABLE IF NOT EXISTS abs_religion (
    geography TEXT NOT NULL,        -- 'POA' or 'SA2'
    geography_code TEXT NOT NULL,   -- e.g. '2150' for POA, '101011001' for SA2
    religion TEXT NOT NULL,         -- Census column key, e.g. 'Christianity_Anglican'
    persons INTEGER,
    loaded_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (geography, geography_code, religion)
);

CREATE INDEX IF NOT EXISTS idx_abs_religion_code ON abs_religion(geography, geography_code);

CREATE TABLE IF NOT EXISTS abs_language (
    geography TEXT NOT NULL,
    geography_code TEXT NOT NULL,
    language TEXT NOT NULL,
    persons INTEGER,
    loaded_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (geography, geography_code, language)
);

CREATE INDEX IF NOT EXISTS idx_abs_language_code ON abs_language(geography, geography_code);

CREATE TABLE IF NOT EXISTS abs_poa_sa2 (
    poa_code TEXT NOT NULL,
    sa2_code TEXT NOT NULL,
    sa2_name TEXT,
    ratio REAL NOT NULL,            -- population-weighted share of POA in this SA2
    PRIMARY KEY (poa_code, sa2_code)
);

CREATE INDEX IF NOT EXISTS idx_abs_poa_sa2_sa2 ON abs_poa_sa2(sa2_code);


-- ---------------------------------------------------------------------
-- Demographic join views: link each church to the ABS population profile
-- of its postcode so the dashboard and Power BI can pull religion /
-- language context without embedding the join logic everywhere.
--
-- Coverage: 16,052/18,451 churches have a postcode (~87%); the remaining
-- 2,283 have neither postcode nor lat/lon and won't appear in these views.
-- ---------------------------------------------------------------------

-- Per-church, per-religion persons count at the church's postcode. Long
-- form: ~600k rows (18k POA-located churches x 34 religions). Filter by
-- church_id on lookup, or GROUP BY religion for national aggregates.
CREATE VIEW IF NOT EXISTS v_church_postcode_religion AS
SELECT
    c.id           AS church_id,
    c.name         AS church_name,
    c.denomination AS church_denomination,
    c.postcode,
    c.state,
    r.religion,
    r.persons
FROM churches c
JOIN abs_religion r
  ON r.geography = 'POA'
 AND r.geography_code = c.postcode
WHERE c.postcode IS NOT NULL AND TRIM(c.postcode) != '';

-- Same shape for language-used-at-home. 41 languages per postcode.
CREATE VIEW IF NOT EXISTS v_church_postcode_language AS
SELECT
    c.id           AS church_id,
    c.name         AS church_name,
    c.postcode,
    c.state,
    l.language,
    l.persons
FROM churches c
JOIN abs_language l
  ON l.geography = 'POA'
 AND l.geography_code = c.postcode
WHERE c.postcode IS NOT NULL AND TRIM(c.postcode) != '';

-- Best-guess denomination per church with ABS religion-key mapping.
-- Priority: explicit churches.denomination > AIS 2023 program classification.
-- The mapping covers the major Christian denominations and the largest
-- non-Christian groups present on churches.
CREATE VIEW IF NOT EXISTS v_church_denomination AS
WITH ais_class AS (
    -- Pick one classification per ABN, preferring specific denominational
    -- labels over the generic 'Christianity' and 'Religion and faith-based
    -- spirituality' categories.
    SELECT abn, classification
    FROM (
        SELECT
            abn,
            classification,
            ROW_NUMBER() OVER (
                PARTITION BY abn
                ORDER BY CASE classification
                    WHEN 'Catholicism' THEN 1
                    WHEN 'Anglicanism' THEN 1
                    WHEN 'Pentecostalism' THEN 1
                    WHEN 'Baptist' THEN 1
                    WHEN 'Uniting Church' THEN 1
                    WHEN 'Lutheranism' THEN 1
                    WHEN 'Presbyterianism' THEN 1
                    WHEN 'Orthodox Christianity' THEN 1
                    WHEN 'Buddhism' THEN 1
                    WHEN 'Islam' THEN 1
                    WHEN 'Hinduism' THEN 1
                    WHEN 'Judaism' THEN 1
                    WHEN 'Sikhism' THEN 1
                    ELSE 9
                END, program_name
            ) AS rn
        FROM acnc_ais_programs
        WHERE ais_year = 2023
    )
    WHERE rn = 1
),
derived AS (
    SELECT
        c.id AS church_id,
        c.name,
        c.postcode,
        c.state,
        c.abn,
        COALESCE(
            c.denomination,
            CASE a.classification
                WHEN 'Catholicism'          THEN 'Catholic'
                WHEN 'Anglicanism'          THEN 'Anglican'
                WHEN 'Pentecostalism'       THEN 'Pentecostal'
                WHEN 'Baptist'              THEN 'Baptist'
                WHEN 'Uniting Church'       THEN 'Uniting'
                WHEN 'Lutheranism'          THEN 'Lutheran'
                WHEN 'Presbyterianism'      THEN 'Presbyterian'
                WHEN 'Orthodox Christianity' THEN 'Orthodox'
                WHEN 'Buddhism'             THEN 'Buddhist'
                WHEN 'Islam'                THEN 'Muslim'
                WHEN 'Hinduism'             THEN 'Hindu'
                WHEN 'Judaism'              THEN 'Jewish'
                WHEN 'Sikhism'              THEN 'Sikh'
                ELSE NULL
            END
        ) AS denomination,
        COALESCE(c.denomination, a.classification) AS inference_source
    FROM churches c
    LEFT JOIN ais_class a ON a.abn = c.abn
)
SELECT
    d.church_id,
    d.name,
    d.postcode,
    d.state,
    d.abn,
    d.denomination,
    CASE d.denomination
        WHEN 'Anglican'               THEN 'christianity_anglican'
        WHEN 'Catholic'               THEN 'christianity_catholic'
        WHEN 'Baptist'                THEN 'christianity_baptist'
        WHEN 'Pentecostal'            THEN 'christianity_pentecostal'
        WHEN 'Uniting'                THEN 'christianity_uniting_church'
        WHEN 'Presbyterian'           THEN 'christinty_prsbytrin_refrmd'
        WHEN 'Reformed'               THEN 'christinty_prsbytrin_refrmd'
        WHEN 'Lutheran'               THEN 'christianity_lutheran'
        WHEN 'Seventh-day Adventist'  THEN 'christnty_sevnth_dy_advntst'
        WHEN 'Orthodox'               THEN 'christianity_eastrn_orthdox'
        WHEN 'Churches of Christ'     THEN 'christianity_church_christ'
        WHEN 'Brethren in Christ'     THEN 'christianity_brethren'
        WHEN 'Brethren'               THEN 'christianity_brethren'
        WHEN 'Buddhist'               THEN 'buddhism'
        WHEN 'Muslim'                 THEN 'islam'
        WHEN 'Hindu'                  THEN 'hinduism'
        WHEN 'Jewish'                 THEN 'judaism'
        WHEN 'Sikh'                   THEN 'othr_rel_sikhism'
        ELSE NULL
    END AS religion_code,
    d.inference_source
FROM derived d
WHERE d.denomination IS NOT NULL;

-- ---------------------------------------------------------------------
-- Tier 1 biblical reference datasets: cross-references, lectionary, ISBE.
-- Each table is an external dataset keyed by book/chapter/verse so the
-- per-sermon ``bible_references`` table can join to them for centrality,
-- lectionary adherence, and topical coverage analysis.
-- ---------------------------------------------------------------------

-- OpenBible.info verse-to-verse cross-references (~340k rows, CC-BY 4.0).
-- Source: https://www.openbible.info/labs/cross-references/ (mirrored via
-- scrollmapper/bible_databases 2025 branch). Verses are stored in canonical
-- 66-book form matching bible_references.book. ``to_verse_end`` equals
-- ``to_verse_start`` for single-verse targets so it can participate in a
-- plain composite primary key.
CREATE TABLE IF NOT EXISTS bible_cross_refs (
    from_book TEXT NOT NULL,
    from_chapter INTEGER NOT NULL,
    from_verse INTEGER NOT NULL,
    to_book TEXT NOT NULL,
    to_chapter INTEGER NOT NULL,
    to_verse_start INTEGER NOT NULL,
    to_verse_end INTEGER NOT NULL,
    votes INTEGER DEFAULT 0,
    loaded_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (from_book, from_chapter, from_verse,
                 to_book, to_chapter, to_verse_start, to_verse_end)
);

CREATE INDEX IF NOT EXISTS idx_xref_from   ON bible_cross_refs(from_book, from_chapter, from_verse);
CREATE INDEX IF NOT EXISTS idx_xref_to     ON bible_cross_refs(to_book, to_chapter, to_verse_start);
CREATE INDEX IF NOT EXISTS idx_xref_votes  ON bible_cross_refs(votes);

-- Revised Common Lectionary (Vanderbilt, 3-year A/B/C cycle).
-- Source: https://lectionary.library.vanderbilt.edu/. Only the four
-- reading citations (first, psalm, second, gospel) are imported -- Collect
-- prayers and Art URLs are (c) Consultation on Common Texts and excluded.
-- Citations are facts (uncopyrightable under AU law) and stored both raw
-- (``reference_text``) and parsed to canonical book/chapter/verse for
-- joining to bible_references.
CREATE TABLE IF NOT EXISTS rcl_readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_year TEXT NOT NULL,
    liturgical_date TEXT NOT NULL,
    calendar_date TEXT,
    season TEXT,
    reading_order INTEGER NOT NULL,
    reading_type TEXT NOT NULL,
    reference_text TEXT NOT NULL,
    book TEXT,
    chapter INTEGER,
    verse_start INTEGER,
    verse_end INTEGER,
    loaded_at TEXT DEFAULT (datetime('now')),
    UNIQUE(cycle_year, liturgical_date, reading_order)
);

CREATE INDEX IF NOT EXISTS idx_rcl_calendar ON rcl_readings(cycle_year, calendar_date);
CREATE INDEX IF NOT EXISTS idx_rcl_passage  ON rcl_readings(book, chapter);

-- ISBE 1915 (International Standard Bible Encyclopedia, public domain).
-- One row per headword article; the body is cleaned plain text. The
-- companion isbe_entry_refs table is the passage-bag for each article,
-- populated by parsing scripture citations out of the body.
CREATE TABLE IF NOT EXISTS isbe_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    headword TEXT NOT NULL UNIQUE,
    slug TEXT NOT NULL,
    body TEXT,
    source TEXT DEFAULT 'isbe-1915',
    loaded_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_isbe_slug ON isbe_entries(slug);

CREATE TABLE IF NOT EXISTS isbe_entry_refs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id INTEGER NOT NULL REFERENCES isbe_entries(id) ON DELETE CASCADE,
    book TEXT NOT NULL,
    chapter INTEGER NOT NULL,
    verse_start INTEGER,
    verse_end INTEGER,
    reference_text TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_isbe_entry_ref
    ON isbe_entry_refs(entry_id, book, chapter,
                       COALESCE(verse_start, 0),
                       COALESCE(verse_end, 0));
CREATE INDEX IF NOT EXISTS idx_isbe_refs_passage ON isbe_entry_refs(book, chapter, verse_start);

-- Denominational alignment: for each church with a known denomination,
-- how many residents in its postcode share that affiliation, and what
-- share of the stated-religion population that is. High scores mean the
-- church is in a demographically aligned area.
--
-- Denominator excludes 'No religion', 'Secular beliefs', and 'Religious
-- affiliation not stated' so the ratio reflects aligned-of-those-who-said.
CREATE VIEW IF NOT EXISTS v_church_denom_alignment AS
SELECT
    d.church_id,
    d.name,
    d.postcode,
    d.state,
    d.denomination,
    d.religion_code,
    COALESCE(r.persons, 0) AS persons_matching,
    (SELECT SUM(ar.persons)
       FROM abs_religion ar
      WHERE ar.geography = 'POA'
        AND ar.geography_code = d.postcode
        AND ar.religion NOT IN (
            'sb_osb_nra_nr', 'sb_osb_nra_sb', 'sb_osb_nra_osb',
            'religious_affiliation_ns'
        )
    ) AS persons_with_stated_religion,
    CASE
        WHEN (SELECT SUM(ar.persons)
                FROM abs_religion ar
               WHERE ar.geography = 'POA'
                 AND ar.geography_code = d.postcode
                 AND ar.religion NOT IN (
                    'sb_osb_nra_nr', 'sb_osb_nra_sb', 'sb_osb_nra_osb',
                    'religious_affiliation_ns'
                 )) > 0
        THEN 1.0 * COALESCE(r.persons, 0) /
             (SELECT SUM(ar.persons)
                FROM abs_religion ar
               WHERE ar.geography = 'POA'
                 AND ar.geography_code = d.postcode
                 AND ar.religion NOT IN (
                    'sb_osb_nra_nr', 'sb_osb_nra_sb', 'sb_osb_nra_osb',
                    'religious_affiliation_ns'
                 ))
        ELSE NULL
    END AS alignment_pct
FROM v_church_denomination d
LEFT JOIN abs_religion r
  ON r.geography = 'POA'
 AND r.geography_code = d.postcode
 AND r.religion = d.religion_code
WHERE d.postcode IS NOT NULL AND TRIM(d.postcode) != ''
  AND d.religion_code IS NOT NULL;

-- YouTube channel engagement stats, pulled from the Data API v3
-- channels.list endpoint. Time-series: one row per (channel_id, fetched_at)
-- so growth over time can be computed. `subscriber_count` is NULL when the
-- channel hides its sub count (YouTube masks the exact number for small
-- channels and on opt-out), in which case `hidden_subscriber_count` is 1.
-- `church_id` is populated when the fetch resolves a channel to an owning
-- church via rss_feed_url; it is nullable so orphan channels (YT stats
-- pulled ahead of a church row) still land.
CREATE TABLE IF NOT EXISTS youtube_channel_stats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id TEXT NOT NULL,
    church_id INTEGER REFERENCES churches(id) ON DELETE SET NULL,
    title TEXT,
    description TEXT,
    custom_url TEXT,
    country TEXT,
    published_at TEXT,
    subscriber_count INTEGER,
    view_count INTEGER,
    video_count INTEGER,
    hidden_subscriber_count INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (channel_id, fetched_at)
);

CREATE INDEX IF NOT EXISTS idx_yt_stats_channel ON youtube_channel_stats(channel_id);
CREATE INDEX IF NOT EXISTS idx_yt_stats_church ON youtube_channel_stats(church_id);
CREATE INDEX IF NOT EXISTS idx_yt_stats_fetched ON youtube_channel_stats(fetched_at);

-- Per-sermon transcript payloads fetched via yt-dlp from YouTube's subtitle
-- endpoint (no video download). One row per sermon; re-fetches UPSERT so a
-- sermon always has its latest transcript. ``status`` distinguishes
-- success from benign failure modes (no_captions, unavailable) so a
-- bulk backfill loop can skip already-attempted sermons without retrying
-- every run.
CREATE TABLE IF NOT EXISTS sermon_transcripts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sermon_id INTEGER NOT NULL UNIQUE REFERENCES sermons(id) ON DELETE CASCADE,
    video_id TEXT,
    language TEXT,               -- e.g. 'en-AU', 'en', 'en-orig'
    source TEXT,                 -- 'yt-dlp-manual' | 'yt-dlp-auto'
    status TEXT NOT NULL,        -- success | no_captions | unavailable | error
    text TEXT,                   -- plain text, one line per cue
    segments_json TEXT,          -- JSON list of {start,end,text}
    error_detail TEXT,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_sermon_transcripts_status ON sermon_transcripts(status);
CREATE INDEX IF NOT EXISTS idx_sermon_transcripts_video ON sermon_transcripts(video_id);
"""


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    # Register normalise_website() as a SQL UDF so JOINs and WHEREs can
    # match URLs the same way upserts canonicalise them (lowercase host,
    # strip leading www., strip trailing slash). Without this, a join on
    # raw c.website vs sc.website misses rows whenever seed URLs differ
    # in trailing slash or scheme casing.
    conn.create_function("normalise_website", 1, normalise_website, deterministic=True)
    return conn


# Columns added after the initial schema. Kept here so `init_db` can migrate
# existing databases in place via ALTER TABLE — CREATE TABLE IF NOT EXISTS
# alone will not add columns to a pre-existing table.
_SERMON_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("preacher", "TEXT"),
    ("series_name", "TEXT"),
    ("episode_number", "INTEGER"),
    ("image_url", "TEXT"),
    ("keywords", "TEXT"),
    ("transcript_url", "TEXT"),
)

_CHURCH_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("feed_type", "TEXT DEFAULT 'unknown'"),
    ("last_fetched_at", "TEXT"),
    ("last_fetched_status", "TEXT"),
    ("last_sermon_date", "TEXT"),
    ("etag", "TEXT"),
    ("last_modified", "TEXT"),
    ("triage_notes", "TEXT"),
    ("import_source", "TEXT"),
    ("postcode", "TEXT"),
    ("abn", "TEXT"),
    ("legal_name", "TEXT"),
)

_SITE_CRAWL_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("sermons_pages", "INTEGER DEFAULT 0"),
    ("beliefs_pages", "INTEGER DEFAULT 0"),
    ("governance_pages", "INTEGER DEFAULT 0"),
    ("staff_pages", "INTEGER DEFAULT 0"),
    ("about_pages", "INTEGER DEFAULT 0"),
)

_SITE_LINKS_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("resolved_feed_url", "TEXT"),
    ("resolved_at", "TEXT"),
    ("resolve_status", "TEXT"),
    ("resolve_error", "TEXT"),
)


def _migrate_sermon_columns(conn: sqlite3.Connection) -> None:
    table_exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='sermons'"
    ).fetchone()
    if not table_exists:
        return  # Fresh DB: SCHEMA_SQL will create the table with all columns.
    existing = {row[1] for row in conn.execute("PRAGMA table_info(sermons)")}
    for col, coltype in _SERMON_MIGRATION_COLUMNS:
        if col not in existing:
            conn.execute(f"ALTER TABLE sermons ADD COLUMN {col} {coltype}")


def _migrate_church_columns(conn: sqlite3.Connection) -> None:
    table_exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='churches'"
    ).fetchone()
    if not table_exists:
        return
    existing = {row[1] for row in conn.execute("PRAGMA table_info(churches)")}
    for col, coltype in _CHURCH_MIGRATION_COLUMNS:
        if col not in existing:
            conn.execute(f"ALTER TABLE churches ADD COLUMN {col} {coltype}")
    # Seed legal_name from name for ACNC-imported rows that predate the
    # column split. Idempotent: only fills rows where legal_name IS NULL.
    conn.execute(
        """UPDATE churches
              SET legal_name = name
            WHERE import_source = 'acnc' AND legal_name IS NULL"""
    )


def _migrate_site_crawl_columns(conn: sqlite3.Connection) -> None:
    table_exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='site_crawls'"
    ).fetchone()
    if not table_exists:
        return
    existing = {row[1] for row in conn.execute("PRAGMA table_info(site_crawls)")}
    for col, coltype in _SITE_CRAWL_MIGRATION_COLUMNS:
        if col not in existing:
            conn.execute(f"ALTER TABLE site_crawls ADD COLUMN {col} {coltype}")


def _migrate_site_links_columns(conn: sqlite3.Connection) -> None:
    table_exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='site_links'"
    ).fetchone()
    if not table_exists:
        return
    existing = {row[1] for row in conn.execute("PRAGMA table_info(site_links)")}
    for col, coltype in _SITE_LINKS_MIGRATION_COLUMNS:
        if col not in existing:
            conn.execute(f"ALTER TABLE site_links ADD COLUMN {col} {coltype}")


def init_db(db_path: Path | None = None) -> Path:
    path = db_path or config.DB_PATH
    config.ensure_data_dirs()
    with connect(path) as conn:
        # Migrate columns first so indexes in SCHEMA_SQL succeed.
        _migrate_sermon_columns(conn)
        _migrate_site_crawl_columns(conn)
        _migrate_site_links_columns(conn)
        _migrate_church_columns(conn)
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    return path


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def upsert_church(conn: sqlite3.Connection, church: dict) -> int:
    """Insert or update a church by rss_feed_url, ABN, or name+city."""
    cur = conn.cursor()
    existing = None
    if church.get("rss_feed_url"):
        existing = cur.execute(
            "SELECT id FROM churches WHERE rss_feed_url = ?",
            (church["rss_feed_url"],),
        ).fetchone()
    if not existing and church.get("abn"):
        existing = cur.execute(
            "SELECT id FROM churches WHERE abn = ?",
            (church["abn"],),
        ).fetchone()
    if not existing:
        # Match against either column with whichever identifiers are
        # provided. This lets an update carrying only legal_name find a
        # row stored under name (and vice versa), which matters when a
        # curated display name has been set on a row whose legal_name is
        # still blank from a pre-split import.
        probes = [v for v in (church.get("name"), church.get("legal_name")) if v]
        if probes:
            clauses: list[str] = []
            params: list = []
            for v in probes:
                clauses.extend(("name = ?", "legal_name = ?"))
                params.extend((v, v))
            params.append(church.get("city"))
            existing = cur.execute(
                f"SELECT id FROM churches "
                f"WHERE ({' OR '.join(clauses)}) "
                f"  AND IFNULL(city,'') = IFNULL(?, '')",
                params,
            ).fetchone()

    fields = (
        "name",
        "legal_name",
        "denomination",
        "website",
        "rss_feed_url",
        "city",
        "state",
        "country",
        "postcode",
        "abn",
        "lat",
        "lon",
    )
    values = tuple(church.get(f) for f in fields)

    if existing:
        cur.execute(
            f"""UPDATE churches SET
                   name = COALESCE(?, name),
                   legal_name = COALESCE(?, legal_name),
                   denomination = COALESCE(?, denomination),
                   website = COALESCE(?, website),
                   rss_feed_url = COALESCE(?, rss_feed_url),
                   city = COALESCE(?, city),
                   state = COALESCE(?, state),
                   country = COALESCE(?, country),
                   postcode = COALESCE(?, postcode),
                   abn = COALESCE(?, abn),
                   lat = COALESCE(?, lat),
                   lon = COALESCE(?, lon),
                   updated_at = datetime('now')
               WHERE id = ?""",
            values + (existing["id"],),
        )
        return int(existing["id"])
    cur.execute(
        f"INSERT INTO churches ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
        values,
    )
    return int(cur.lastrowid)


def insert_sermon(conn: sqlite3.Connection, sermon: dict) -> int | None:
    """Insert a sermon; return its id, or None if it was a duplicate GUID."""
    cur = conn.cursor()
    cur.execute(
        """INSERT OR IGNORE INTO sermons
              (church_id, title, author, preacher, summary, sermon_date, published_at,
               audio_url, duration_seconds, guid, source_link,
               series_name, episode_number, image_url, keywords, transcript_url)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            sermon["church_id"],
            sermon["title"],
            sermon.get("author"),
            sermon.get("preacher"),
            sermon.get("summary"),
            sermon.get("sermon_date"),
            sermon.get("published_at"),
            sermon.get("audio_url"),
            sermon.get("duration_seconds"),
            sermon["guid"],
            sermon.get("source_link"),
            sermon.get("series_name"),
            sermon.get("episode_number"),
            sermon.get("image_url"),
            sermon.get("keywords"),
            sermon.get("transcript_url"),
        ),
    )
    if cur.rowcount == 0:
        return None
    return int(cur.lastrowid)


def insert_bible_refs(conn: sqlite3.Connection, sermon_id: int, refs: list[dict]) -> None:
    if not refs:
        return
    conn.executemany(
        """INSERT INTO bible_references
              (sermon_id, book, chapter, verse_start, verse_end, reference_text, confidence)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                sermon_id,
                r["book"],
                r["chapter"],
                r.get("verse_start"),
                r.get("verse_end"),
                r.get("reference_text"),
                r.get("confidence", 1.0),
            )
            for r in refs
        ],
    )


def insert_themes(conn: sqlite3.Connection, sermon_id: int, themes: list[dict]) -> None:
    if not themes:
        return
    conn.executemany(
        "INSERT INTO themes (sermon_id, theme, confidence) VALUES (?, ?, ?)",
        [(sermon_id, t["theme"], t.get("confidence", 1.0)) for t in themes],
    )


def insert_feed_log(conn: sqlite3.Connection, log: dict) -> int:
    """Record per-feed ingest result."""
    cur = conn.execute(
        """INSERT INTO feed_ingest_log
              (run_id, church_id, feed_url, status,
               sermons_found, sermons_added, bible_refs_added, themes_added,
               error_detail, duration_ms)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            log["run_id"],
            log["church_id"],
            log["feed_url"],
            log["status"],
            log.get("sermons_found", 0),
            log.get("sermons_added", 0),
            log.get("bible_refs_added", 0),
            log.get("themes_added", 0),
            log.get("error_detail"),
            log.get("duration_ms"),
        ),
    )
    return int(cur.lastrowid)


def record_feed_candidate(
    conn: sqlite3.Connection, url: str, source: str, notes: str | None = None
) -> None:
    conn.execute(
        """INSERT INTO feed_candidates (url, source, notes)
           VALUES (?, ?, ?)
           ON CONFLICT(url) DO UPDATE SET
               source = excluded.source,
               notes = excluded.notes""",
        (url, source, notes),
    )


def start_run(conn: sqlite3.Connection, command: str) -> int:
    cur = conn.execute(
        "INSERT INTO ingestion_runs (command, started_at) VALUES (?, datetime('now'))",
        (command,),
    )
    return int(cur.lastrowid)


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    feeds_processed: int,
    sermons_added: int,
    errors: int,
    notes: str | None = None,
) -> None:
    conn.execute(
        """UPDATE ingestion_runs
              SET finished_at = datetime('now'),
                  feeds_processed = ?,
                  sermons_added = ?,
                  errors = ?,
                  notes = ?
            WHERE id = ?""",
        (feeds_processed, sermons_added, errors, notes, run_id),
    )


def update_fetch_state(
    conn: sqlite3.Connection,
    church_id: int,
    *,
    status: str,
    last_sermon_date: Optional[str] = None,
    etag: Optional[str] = None,
    last_modified: Optional[str] = None,
) -> None:
    """Record the result of a feed fetch on the churches row."""
    conn.execute(
        """UPDATE churches
              SET last_fetched_at = datetime('now'),
                  last_fetched_status = ?,
                  last_sermon_date = COALESCE(?, last_sermon_date),
                  etag = COALESCE(?, etag),
                  last_modified = COALESCE(?, last_modified),
                  updated_at = datetime('now')
            WHERE id = ?""",
        (status, last_sermon_date, etag, last_modified, church_id),
    )


def upsert_crawl_state(conn: sqlite3.Connection, row: dict) -> int:
    """Insert or update a crawl_state entry by (directory_url, church_url)."""
    cur = conn.execute(
        """INSERT INTO crawl_state
              (directory_url, denomination, state, church_url, church_name,
               status, feed_urls, error_detail, processed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(directory_url, church_url) DO UPDATE SET
               denomination = COALESCE(excluded.denomination, denomination),
               state = COALESCE(excluded.state, state),
               church_name = COALESCE(excluded.church_name, church_name),
               status = excluded.status,
               feed_urls = COALESCE(excluded.feed_urls, feed_urls),
               error_detail = excluded.error_detail,
               processed_at = excluded.processed_at""",
        (
            row["directory_url"],
            row.get("denomination"),
            row.get("state"),
            row["church_url"],
            row.get("church_name"),
            row.get("status", "pending"),
            row.get("feed_urls"),
            row.get("error_detail"),
            row.get("processed_at"),
        ),
    )
    return int(cur.lastrowid)


def get_processed_church_urls(
    conn: sqlite3.Connection, directory_url: str
) -> set[str]:
    """Return church URLs already processed for a given directory crawl."""
    rows = conn.execute(
        "SELECT church_url FROM crawl_state "
        "WHERE directory_url = ? AND status != 'pending'",
        (directory_url,),
    ).fetchall()
    return {r["church_url"] for r in rows}


def count_crawl_state(
    conn: sqlite3.Connection, directory_url: str
) -> dict[str, int]:
    """Return {status: count} breakdown for a directory crawl."""
    rows = conn.execute(
        "SELECT status, COUNT(*) as c FROM crawl_state "
        "WHERE directory_url = ? GROUP BY status",
        (directory_url,),
    ).fetchall()
    return {r["status"]: r["c"] for r in rows}


# ---------------------------------------------------------------------------
# site_crawls helpers (full-site markdown crawls via crawl4ai)
# ---------------------------------------------------------------------------


def normalise_website(url: str) -> str:
    """Return a dedup-friendly form of a church website URL.

    Lowercases host, drops leading ``www.``, strips trailing slash. Keeps
    the path so two churches sharing a host but different path prefixes
    remain distinct. Returns an empty string for unparseable input.
    """
    from urllib.parse import urlparse

    if not url:
        return ""
    raw = url.strip()
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parsed = urlparse(raw)
    except Exception:
        return ""
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    path = parsed.path or ""
    if path.endswith("/"):
        path = path[:-1]
    scheme = parsed.scheme or "https"
    return f"{scheme}://{host}{path}"


def upsert_site_crawl(conn: sqlite3.Connection, row: dict) -> int:
    """Insert or update a site_crawls entry keyed on normalised website.

    Expected keys: website, church_id (optional), status, output_dir,
    pages_crawled, pages_failed, bytes_written, had_sitemap, duration_s,
    error_detail, last_attempt_at, last_crawled_at. ``first_crawled_at``
    is set the first time a success-ish status lands.
    """
    website = normalise_website(row["website"])
    if not website:
        raise ValueError(f"cannot normalise website: {row.get('website')!r}")

    cur = conn.execute(
        """INSERT INTO site_crawls
              (website, church_id, status, output_dir,
               pages_crawled, pages_failed, bytes_written,
               had_sitemap, duration_s, error_detail,
               sermons_pages, beliefs_pages, governance_pages,
               staff_pages, about_pages,
               first_crawled_at, last_crawled_at, last_attempt_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(website) DO UPDATE SET
               church_id = COALESCE(excluded.church_id, church_id),
               status = excluded.status,
               output_dir = COALESCE(excluded.output_dir, output_dir),
               pages_crawled = COALESCE(excluded.pages_crawled, pages_crawled),
               pages_failed = COALESCE(excluded.pages_failed, pages_failed),
               bytes_written = COALESCE(excluded.bytes_written, bytes_written),
               had_sitemap = COALESCE(excluded.had_sitemap, had_sitemap),
               duration_s = COALESCE(excluded.duration_s, duration_s),
               error_detail = excluded.error_detail,
               sermons_pages = COALESCE(excluded.sermons_pages, sermons_pages),
               beliefs_pages = COALESCE(excluded.beliefs_pages, beliefs_pages),
               governance_pages = COALESCE(excluded.governance_pages, governance_pages),
               staff_pages = COALESCE(excluded.staff_pages, staff_pages),
               about_pages = COALESCE(excluded.about_pages, about_pages),
               first_crawled_at = COALESCE(site_crawls.first_crawled_at, excluded.first_crawled_at),
               last_crawled_at = COALESCE(excluded.last_crawled_at, site_crawls.last_crawled_at),
               last_attempt_at = COALESCE(excluded.last_attempt_at, site_crawls.last_attempt_at)
           """,
        (
            website,
            row.get("church_id"),
            row.get("status", "pending"),
            row.get("output_dir"),
            row.get("pages_crawled"),
            row.get("pages_failed"),
            row.get("bytes_written"),
            row.get("had_sitemap"),
            row.get("duration_s"),
            row.get("error_detail"),
            row.get("sermons_pages"),
            row.get("beliefs_pages"),
            row.get("governance_pages"),
            row.get("staff_pages"),
            row.get("about_pages"),
            row.get("first_crawled_at"),
            row.get("last_crawled_at"),
            row.get("last_attempt_at"),
        ),
    )
    return int(cur.lastrowid)


def get_sites_needing_crawl(
    conn: sqlite3.Connection,
    *,
    stale_days: int = 30,
    include_errors: bool = False,
    state: Optional[str] = None,
    denomination: Optional[str] = None,
    websites: Optional[list[str]] = None,
    name_contains: Optional[list[str]] = None,
    limit: Optional[int] = None,
) -> list[dict]:
    """Return churches whose website should be crawled now.

    A site qualifies if any of:
      - no site_crawls row yet (never attempted)
      - status in {'error','partial'} and include_errors is True
      - last_crawled_at older than stale_days

    Returns a list of {church_id, name, website, last_crawled_at, status}
    dicts, ordered oldest-first so the resume path is predictable.
    """
    clauses = ["c.website IS NOT NULL", "TRIM(c.website) != ''"]
    params: list = []
    # Drop social-media profile URLs that some seeds put in churches.website.
    # YouTube + Wix stay in (sermon channels / church-hosted Wix sites are
    # legitimate crawl targets); Facebook/Instagram/Twitter/X/TikTok/LinkedIn
    # are dropped — they're profile pages, not church websites, and they
    # consistently burn site_timeout=180s on Playwright anti-bot blocks.
    for host in (
        "facebook.com", "fb.com", "instagram.com",
        "twitter.com", "x.com", "tiktok.com", "linkedin.com",
    ):
        clauses.append("LOWER(c.website) NOT LIKE ?")
        params.append(f"%{host}%")
    if state:
        clauses.append("UPPER(c.state) = UPPER(?)")
        params.append(state)
    if denomination:
        clauses.append("LOWER(c.denomination) = LOWER(?)")
        params.append(denomination)
    if websites:
        # Match against either the stored or normalised form so the user
        # can pass either.
        placeholders = ", ".join("?" for _ in websites)
        clauses.append(f"c.website IN ({placeholders})")
        params.extend(websites)
    if name_contains:
        # OR across tokens: a site qualifies if ANY token appears in its
        # name OR website. Intended for narrowing broad runs to likely
        # churches (e.g. --name-contains church --name-contains parish).
        token_clauses = []
        for token in name_contains:
            token_clauses.append(
                "(LOWER(c.name) LIKE ? OR LOWER(c.website) LIKE ?)"
            )
            needle = f"%{token.lower()}%"
            params.extend([needle, needle])
        clauses.append("(" + " OR ".join(token_clauses) + ")")

    # Staleness / retry condition. sc.* columns are NULL when no crawl yet.
    # When specific websites are requested the user has already expressed
    # intent, so bypass the staleness gate entirely.
    if not websites:
        retry_bits = ["sc.website IS NULL"]
        # Stale-but-previously-successful sites. last_crawled_at is only set
        # on a success/partial commit, so NULL means "attempted but never
        # succeeded" — those should only re-enter via include_errors.
        retry_bits.append(
            "(sc.last_crawled_at IS NOT NULL AND "
            "datetime(sc.last_crawled_at) < datetime('now', ?))"
        )
        params.append(f"-{int(stale_days)} days")
        if include_errors:
            retry_bits.append("sc.status IN ('error', 'partial')")
        clauses.append("(" + " OR ".join(retry_bits) + ")")

    sql = (
        "SELECT c.id AS church_id, c.name, c.website, "
        "       sc.status AS status, sc.last_crawled_at AS last_crawled_at "
        "FROM churches c "
        "LEFT JOIN site_crawls sc "
        "  ON normalise_website(sc.website) = normalise_website(c.website) "
        "WHERE " + " AND ".join(clauses) + " "
        "ORDER BY sc.last_crawled_at IS NULL DESC, sc.last_crawled_at ASC, c.id ASC"
    )
    if limit:
        sql += f" LIMIT {int(limit)}"

    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def count_site_crawls(conn: sqlite3.Connection) -> dict[str, int]:
    """Return {status: count} breakdown for all site_crawls."""
    rows = conn.execute(
        "SELECT status, COUNT(*) AS c FROM site_crawls GROUP BY status"
    ).fetchall()
    return {r["status"]: r["c"] for r in rows}


def upsert_site_link(conn: sqlite3.Connection, row: dict) -> None:
    """Upsert into site_links, preserving user-set ``status`` and ``notes``.

    Expected keys: church_id, domain, kind, target, host, label, category,
    source_page, source_count. ``first_seen_at`` is set on insert only;
    ``last_seen_at`` and ``source_count`` are refreshed on every re-extract.
    """
    conn.execute(
        """INSERT INTO site_links (
               church_id, domain, kind, target, host, label, category,
               source_page, source_count, first_seen_at, last_seen_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
           ON CONFLICT(domain, kind, target) DO UPDATE SET
               church_id    = excluded.church_id,
               host         = excluded.host,
               label        = excluded.label,
               category     = excluded.category,
               source_page  = excluded.source_page,
               source_count = excluded.source_count,
               last_seen_at = datetime('now')
        """,
        (
            row.get("church_id"),
            row["domain"],
            row["kind"],
            row["target"],
            row.get("host"),
            row.get("label"),
            row.get("category"),
            row.get("source_page"),
            int(row.get("source_count", 1)),
        ),
    )


def count_site_links(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    """Return {kind: {status: count}} breakdown for all site_links rows."""
    rows = conn.execute(
        "SELECT kind, status, COUNT(*) AS c FROM site_links GROUP BY kind, status"
    ).fetchall()
    out: dict[str, dict[str, int]] = {}
    for r in rows:
        out.setdefault(r["kind"], {})[r["status"]] = r["c"]
    return out


# ---------------------------------------------------------------------------
# youtube_channel_stats helpers
# ---------------------------------------------------------------------------


def get_youtube_channels_for_stats(
    conn: sqlite3.Connection,
    *,
    since_hours: float = 24.0,
    limit: Optional[int] = None,
    church_id: Optional[int] = None,
    channel_id: Optional[str] = None,
) -> list[dict]:
    """Return churches with a YouTube Atom feed that need a stats refresh.

    A channel qualifies if any of:
      - no youtube_channel_stats row yet
      - the most recent fetched_at is older than ``since_hours``

    ``church_id`` or ``channel_id`` narrow the plan to a single target.
    Returns ``[{church_id, name, channel_id, last_fetched_at}, ...]`` ordered
    oldest-first so repeated runs cycle through uniformly.
    """
    # The Atom feed URL is canonical: `.../videos.xml?channel_id=UCxxx`.
    feed_prefix = "https://www.youtube.com/feeds/videos.xml?channel_id="
    clauses = ["c.rss_feed_url LIKE ?"]
    params: list = [feed_prefix + "%"]

    if church_id is not None:
        clauses.append("c.id = ?")
        params.append(church_id)
    if channel_id is not None:
        clauses.append("c.rss_feed_url = ?")
        params.append(feed_prefix + channel_id)

    sql = f"""
        WITH latest AS (
            SELECT channel_id, MAX(fetched_at) AS last_fetched_at
              FROM youtube_channel_stats
             GROUP BY channel_id
        )
        SELECT
            c.id AS church_id,
            c.name,
            SUBSTR(c.rss_feed_url, LENGTH(?) + 1) AS channel_id,
            l.last_fetched_at
          FROM churches c
          LEFT JOIN latest l
            ON l.channel_id = SUBSTR(c.rss_feed_url, LENGTH(?) + 1)
         WHERE {' AND '.join(clauses)}
           AND (l.last_fetched_at IS NULL
                OR datetime(l.last_fetched_at) < datetime('now', ?))
         ORDER BY l.last_fetched_at IS NULL DESC,
                  l.last_fetched_at ASC,
                  c.id ASC
    """
    # Prepend the two feed_prefix args used inside SUBSTR for channel-id
    # extraction, then the filter clause params, then the staleness window.
    final_params: list = [feed_prefix, feed_prefix] + params + [
        f"-{int(since_hours * 60)} minutes"
    ]
    if limit:
        sql += f" LIMIT {int(limit)}"
    return [dict(r) for r in conn.execute(sql, final_params).fetchall()]


def insert_youtube_channel_stats(
    conn: sqlite3.Connection, stats: dict
) -> Optional[int]:
    """Insert a YouTube channel stats snapshot; return the row id.

    Expected keys: channel_id (required), church_id, title, description,
    custom_url, country, published_at, subscriber_count, view_count,
    video_count, hidden_subscriber_count, fetched_at. Conflict on the
    (channel_id, fetched_at) UNIQUE is ignored so a re-run within the same
    second (rare) is a no-op.
    """
    cur = conn.execute(
        """INSERT OR IGNORE INTO youtube_channel_stats
              (channel_id, church_id, title, description, custom_url,
               country, published_at, subscriber_count, view_count,
               video_count, hidden_subscriber_count, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                   COALESCE(?, datetime('now')))""",
        (
            stats["channel_id"],
            stats.get("church_id"),
            stats.get("title"),
            stats.get("description"),
            stats.get("custom_url"),
            stats.get("country"),
            stats.get("published_at"),
            stats.get("subscriber_count"),
            stats.get("view_count"),
            stats.get("video_count"),
            1 if stats.get("hidden_subscriber_count") else 0,
            stats.get("fetched_at"),
        ),
    )
    if cur.rowcount == 0:
        return None
    return int(cur.lastrowid)


# ---------------------------------------------------------------------------
# sermon_transcripts helpers (YouTube caption backfill via yt-dlp)
# ---------------------------------------------------------------------------


# Cheap LIKE-based filter for YouTube watch URLs. Matches watch?v=, youtu.be,
# /shorts/, /embed/, and /live/ forms across source_link and audio_url. The
# caller still validates via extract_video_id() before calling yt-dlp.
_YOUTUBE_LINK_FILTER = (
    "(source_link LIKE '%youtube.com/watch%' "
    "OR source_link LIKE '%youtu.be/%' "
    "OR source_link LIKE '%youtube.com/shorts/%' "
    "OR source_link LIKE '%youtube.com/embed/%' "
    "OR source_link LIKE '%youtube.com/live/%' "
    "OR audio_url LIKE '%youtube.com/watch%' "
    "OR audio_url LIKE '%youtu.be/%')"
)


def get_sermons_needing_transcripts(
    conn: sqlite3.Connection,
    *,
    church_id: Optional[int] = None,
    limit: Optional[int] = None,
    force: bool = False,
) -> list[dict]:
    """Return sermons on YouTube that have no transcript row yet.

    When ``force`` is true, returns every YouTube-linked sermon regardless of
    any existing transcript row (caller will UPSERT over it). Results are
    ordered newest-sermon-first so a bounded ``--limit`` run prioritises
    fresh content.
    """
    clauses = [_YOUTUBE_LINK_FILTER]
    params: list = []
    if church_id is not None:
        clauses.append("s.church_id = ?")
        params.append(church_id)
    if not force:
        clauses.append(
            "NOT EXISTS (SELECT 1 FROM sermon_transcripts t "
            "            WHERE t.sermon_id = s.id)"
        )

    sql = (
        "SELECT s.id, s.church_id, s.title, s.source_link, s.audio_url, "
        "       s.sermon_date, s.published_at "
        "  FROM sermons s "
        " WHERE " + " AND ".join(clauses) + " "
        " ORDER BY COALESCE(s.sermon_date, s.published_at) DESC, s.id DESC"
    )
    if limit:
        sql += f" LIMIT {int(limit)}"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def upsert_sermon_transcript(conn: sqlite3.Connection, row: dict) -> int:
    """Insert or replace a transcript row keyed on sermon_id.

    Expected keys: sermon_id (required), video_id, language, source, status
    (required), text, segments_json, error_detail, fetched_at.
    """
    cur = conn.execute(
        """INSERT INTO sermon_transcripts
              (sermon_id, video_id, language, source, status,
               text, segments_json, error_detail, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, datetime('now')))
           ON CONFLICT(sermon_id) DO UPDATE SET
               video_id = excluded.video_id,
               language = excluded.language,
               source = excluded.source,
               status = excluded.status,
               text = excluded.text,
               segments_json = excluded.segments_json,
               error_detail = excluded.error_detail,
               fetched_at = excluded.fetched_at""",
        (
            row["sermon_id"],
            row.get("video_id"),
            row.get("language"),
            row.get("source"),
            row["status"],
            row.get("text"),
            row.get("segments_json"),
            row.get("error_detail"),
            row.get("fetched_at"),
        ),
    )
    return int(cur.lastrowid)
