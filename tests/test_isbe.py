"""Tests for ISBE 1915 encyclopedia loader."""

from __future__ import annotations

import json
from pathlib import Path

from church_data import db
from church_data.discovery import isbe

FIX = Path(__file__).parent / "fixtures"
ISBE_HTML = FIX / "isbe_sample.html"


def test_parse_html_entries_extracts_headings_and_refs():
    html = ISBE_HTML.read_text(encoding="utf-8")
    entries = isbe.parse_html_entries(html)

    headwords = [e.headword for e in entries]
    assert "ATONEMENT" in headwords
    assert "SABBATH" in headwords
    assert "COVENANT" in headwords

    atonement = next(e for e in entries if e.headword == "ATONEMENT")
    books = {r[0] for r in atonement.refs}
    # Should pick up Leviticus, Romans, Hebrews, 2 Corinthians
    assert "Leviticus" in books
    assert "Romans" in books
    assert "Hebrews" in books
    assert "2 Corinthians" in books


def test_load_isbe_writes_entries_and_refs(tmp_path):
    path = tmp_path / "isbe.db"
    db.init_db(path)
    conn = db.connect(path)

    html = ISBE_HTML.read_text(encoding="utf-8")
    entries = isbe.parse_html_entries(html)
    stats = isbe.load_isbe(conn, entries)

    assert stats.entries_read == 3
    assert stats.entries_written == 3
    assert stats.refs_written > 0

    # Verify the join works: COVENANT -> Genesis refs
    rows = conn.execute(
        "SELECT r.book, r.chapter FROM isbe_entry_refs r "
        "JOIN isbe_entries e ON e.id = r.entry_id "
        "WHERE e.headword = 'COVENANT' AND r.book = 'Genesis' "
        "ORDER BY r.chapter"
    ).fetchall()
    chapters = [r["chapter"] for r in rows]
    assert 15 in chapters
    assert 17 in chapters


def test_load_isbe_idempotent(tmp_path):
    path = tmp_path / "isbe.db"
    db.init_db(path)
    conn = db.connect(path)

    html = ISBE_HTML.read_text(encoding="utf-8")
    entries = isbe.parse_html_entries(html)

    isbe.load_isbe(conn, entries)
    first_entries = conn.execute("SELECT COUNT(*) FROM isbe_entries").fetchone()[0]
    first_refs = conn.execute("SELECT COUNT(*) FROM isbe_entry_refs").fetchone()[0]

    isbe.load_isbe(conn, entries)
    second_entries = conn.execute("SELECT COUNT(*) FROM isbe_entries").fetchone()[0]
    second_refs = conn.execute("SELECT COUNT(*) FROM isbe_entry_refs").fetchone()[0]

    assert first_entries == second_entries == 3
    assert first_refs == second_refs


def test_json_cache_roundtrip(tmp_path):
    html = ISBE_HTML.read_text(encoding="utf-8")
    entries = isbe.parse_html_entries(html)

    cache = tmp_path / "isbe.json"
    count = isbe.save_json_cache(entries, cache)
    assert count == 3

    # Raw JSON looks sane.
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert "ATONEMENT" in data
    assert "refs" in data["ATONEMENT"]

    # Round-trip back to entries.
    reloaded = isbe.load_json_cache(cache)
    assert {e.headword for e in reloaded} == {"ATONEMENT", "SABBATH", "COVENANT"}
