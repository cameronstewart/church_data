"""Tests for DB schema and upsert helpers using an in-memory database."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from church_data import db


def _fresh_db(tmp_path: Path) -> sqlite3.Connection:
    path = tmp_path / "test.db"
    db.init_db(path)
    conn = db.connect(path)
    return conn


def test_init_creates_all_tables(tmp_path):
    conn = _fresh_db(tmp_path)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"churches", "sermons", "bible_references", "themes", "feed_candidates", "ingestion_runs"} <= tables


def test_init_creates_demographic_views(tmp_path):
    conn = _fresh_db(tmp_path)
    views = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='view'"
    )}
    assert {
        "v_church_postcode_religion",
        "v_church_postcode_language",
        "v_church_denomination",
        "v_church_denom_alignment",
    } <= views


def test_v_church_denom_alignment_computes_ratio(tmp_path):
    """Wire up one church in a postcode with known religion counts and
    confirm the alignment view returns the expected matching-persons
    numerator, stated-religion denominator, and ratio."""
    conn = _fresh_db(tmp_path)
    db.upsert_church(
        conn,
        {
            "name": "Test Anglican Parish",
            "denomination": "Anglican",
            "postcode": "9999",
            "import_source": "seed",
        },
    )
    # 300 Anglicans + 200 Catholics + 100 No Religion (which should be
    # excluded from the denominator) in a synthetic postcode.
    conn.executemany(
        "INSERT INTO abs_religion "
        "(geography, geography_code, religion, persons) VALUES ('POA', ?, ?, ?)",
        [
            ("9999", "christianity_anglican", 300),
            ("9999", "christianity_catholic", 200),
            ("9999", "sb_osb_nra_nr", 100),
        ],
    )
    conn.commit()

    row = conn.execute(
        "SELECT denomination, persons_matching, persons_with_stated_religion, "
        "alignment_pct FROM v_church_denom_alignment"
    ).fetchone()
    assert row is not None
    assert row["denomination"] == "Anglican"
    assert row["persons_matching"] == 300
    # 300 Anglican + 200 Catholic, excludes 100 No Religion
    assert row["persons_with_stated_religion"] == 500
    assert abs(row["alignment_pct"] - 0.6) < 1e-9


def test_upsert_church_is_idempotent(tmp_path):
    conn = _fresh_db(tmp_path)
    spec = {
        "name": "Test Church",
        "denomination": "Anglican",
        "rss_feed_url": "https://example.org/feed.xml",
        "city": "Sydney",
        "state": "NSW",
        "country": "Australia",
    }
    first = db.upsert_church(conn, spec)
    again = db.upsert_church(conn, {**spec, "website": "https://example.org"})
    assert first == again
    row = conn.execute("SELECT website FROM churches WHERE id = ?", (first,)).fetchone()
    assert row["website"] == "https://example.org"


def test_upsert_church_persists_legal_name(tmp_path):
    conn = _fresh_db(tmp_path)
    cid = db.upsert_church(conn, {
        "name": "Grace Community Church",
        "legal_name": "SIMPLYGOD CHURCH INCORPORATED",
        "rss_feed_url": "https://feeds.example/2031032.rss",
        "city": "Connolly",
        "state": "WA",
    })
    row = conn.execute(
        "SELECT name, legal_name FROM churches WHERE id = ?", (cid,)
    ).fetchone()
    assert row["name"] == "Grace Community Church"
    assert row["legal_name"] == "SIMPLYGOD CHURCH INCORPORATED"


def test_migration_backfills_legal_name_for_existing_acnc_rows(tmp_path):
    """A pre-migration DB with import_source='acnc' but no legal_name column
    should get legal_name copied from name on init_db."""
    path = tmp_path / "legacy_acnc.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """CREATE TABLE churches (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               name TEXT NOT NULL,
               import_source TEXT
           );
           INSERT INTO churches (name, import_source)
           VALUES ('SIMPLYGOD CHURCH INCORPORATED', 'acnc'),
                  ('Manual Seed Church', 'seed');
        """
    )
    conn.commit()
    conn.close()

    db.init_db(path)
    with db.connect(path) as conn2:
        acnc_row = conn2.execute(
            "SELECT name, legal_name FROM churches WHERE import_source = 'acnc'"
        ).fetchone()
        seed_row = conn2.execute(
            "SELECT name, legal_name FROM churches WHERE import_source = 'seed'"
        ).fetchone()
        assert acnc_row["legal_name"] == "SIMPLYGOD CHURCH INCORPORATED"
        # Non-ACNC rows are left alone.
        assert seed_row["legal_name"] is None


def test_insert_sermon_dedupes_by_guid(tmp_path):
    conn = _fresh_db(tmp_path)
    church_id = db.upsert_church(conn, {"name": "C", "rss_feed_url": "https://x.example/feed"})
    sermon = {
        "church_id": church_id,
        "title": "Sermon A",
        "guid": "abc",
    }
    first = db.insert_sermon(conn, sermon)
    dup = db.insert_sermon(conn, sermon)
    assert first is not None
    assert dup is None


def test_insert_sermon_stores_extended_metadata(tmp_path):
    conn = _fresh_db(tmp_path)
    church_id = db.upsert_church(conn, {"name": "C", "rss_feed_url": "https://x.example/feed"})
    sermon_id = db.insert_sermon(conn, {
        "church_id": church_id,
        "title": "T",
        "guid": "g-meta",
        "preacher": "Rev Smith",
        "series_name": "Romans",
        "episode_number": 3,
        "image_url": "https://ex.org/i.jpg",
        "keywords": "grace, hope",
        "transcript_url": "https://ex.org/t.vtt",
    })
    row = conn.execute(
        "SELECT preacher, series_name, episode_number, image_url, keywords, transcript_url "
        "FROM sermons WHERE id = ?",
        (sermon_id,),
    ).fetchone()
    assert row["preacher"] == "Rev Smith"
    assert row["series_name"] == "Romans"
    assert row["episode_number"] == 3
    assert row["image_url"] == "https://ex.org/i.jpg"
    assert row["keywords"] == "grace, hope"
    assert row["transcript_url"] == "https://ex.org/t.vtt"


def test_init_db_migrates_existing_sermons_table(tmp_path):
    """Simulate a pre-migration DB (old sermons columns only) and confirm
    init_db adds the new extended-metadata columns in place."""
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """CREATE TABLE churches (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               name TEXT NOT NULL,
               rss_feed_url TEXT UNIQUE
           );
           CREATE TABLE sermons (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               church_id INTEGER NOT NULL,
               title TEXT NOT NULL,
               author TEXT,
               summary TEXT,
               sermon_date TEXT,
               published_at TEXT,
               audio_url TEXT,
               duration_seconds INTEGER,
               guid TEXT NOT NULL UNIQUE,
               source_link TEXT,
               created_at TEXT DEFAULT (datetime('now'))
           );"""
    )
    conn.commit()
    conn.close()

    db.init_db(path)
    conn = db.connect(path)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(sermons)")}
    assert {"preacher", "series_name", "episode_number", "image_url",
            "keywords", "transcript_url"} <= cols


def test_bible_refs_and_themes_roundtrip(tmp_path):
    conn = _fresh_db(tmp_path)
    church_id = db.upsert_church(conn, {"name": "C", "rss_feed_url": "https://x.example/feed"})
    sermon_id = db.insert_sermon(conn, {"church_id": church_id, "title": "T", "guid": "g1"})
    db.insert_bible_refs(
        conn,
        sermon_id,
        [{"book": "Romans", "chapter": 8, "verse_start": 28, "reference_text": "Romans 8:28"}],
    )
    db.insert_themes(conn, sermon_id, [{"theme": "Prayer", "confidence": 0.8}])
    conn.commit()
    refs = conn.execute("SELECT book FROM bible_references WHERE sermon_id = ?", (sermon_id,)).fetchall()
    themes_rows = conn.execute("SELECT theme FROM themes WHERE sermon_id = ?", (sermon_id,)).fetchall()
    assert [r["book"] for r in refs] == ["Romans"]
    assert [t["theme"] for t in themes_rows] == ["Prayer"]
