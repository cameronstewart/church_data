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
