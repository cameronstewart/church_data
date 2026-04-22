"""Tests for OpenBible.info cross-references loader."""

from __future__ import annotations

from pathlib import Path

from church_data import db
from church_data.discovery import cross_refs
from church_data.extract.bible import osis_to_book

FIX = Path(__file__).parent / "fixtures"
XREF_TSV = FIX / "openbible_xref_sample.tsv"


def test_osis_to_book_maps_known_codes():
    assert osis_to_book("Gen") == "Genesis"
    assert osis_to_book("1Cor") == "1 Corinthians"
    assert osis_to_book("Ps") == "Psalms"
    assert osis_to_book("Matt") == "Matthew"
    assert osis_to_book("Rev") == "Revelation"


def test_osis_to_book_case_tolerant():
    assert osis_to_book("gen") == "Genesis"
    assert osis_to_book("1cor") == "1 Corinthians"


def test_osis_to_book_returns_none_for_unknown():
    assert osis_to_book("NoSuchBook") is None
    assert osis_to_book("") is None


def test_cross_refs_loader_writes_rows(tmp_path):
    path = tmp_path / "xref.db"
    db.init_db(path)
    conn = db.connect(path)

    stats = cross_refs.load_cross_refs(conn, XREF_TSV)

    # 10 non-comment rows; 1 has an unknown book ("Foo.1.1") so 9 parse.
    assert stats.rows_read == 10
    assert stats.rows_skipped_unknown_book == 1
    assert stats.rows_written == 9

    # Spot check: Gen 1:1 -> John 1:1 with votes=23
    row = conn.execute(
        "SELECT votes, to_verse_start, to_verse_end FROM bible_cross_refs "
        "WHERE from_book='Genesis' AND from_chapter=1 AND from_verse=1 "
        "  AND to_book='John' AND to_chapter=1"
    ).fetchone()
    assert row["votes"] == 23
    assert row["to_verse_start"] == 1
    assert row["to_verse_end"] == 1

    # Range target: Prov.8.22 -> Prov.8.22-Prov.8.30 should store range.
    row = conn.execute(
        "SELECT to_verse_start, to_verse_end FROM bible_cross_refs "
        "WHERE from_book='Proverbs' AND from_chapter=8 AND from_verse=22 "
        "  AND to_book='Proverbs'"
    ).fetchone()
    assert row["to_verse_start"] == 22
    assert row["to_verse_end"] == 30


def test_cross_refs_loader_idempotent(tmp_path):
    path = tmp_path / "xref.db"
    db.init_db(path)
    conn = db.connect(path)

    cross_refs.load_cross_refs(conn, XREF_TSV)
    first_count = conn.execute("SELECT COUNT(*) FROM bible_cross_refs").fetchone()[0]

    cross_refs.load_cross_refs(conn, XREF_TSV)
    second_count = conn.execute("SELECT COUNT(*) FROM bible_cross_refs").fetchone()[0]

    assert first_count == second_count == 9


def test_cross_refs_dry_run_does_not_write(tmp_path):
    path = tmp_path / "xref.db"
    db.init_db(path)
    conn = db.connect(path)

    stats = cross_refs.load_cross_refs(conn, XREF_TSV, dry_run=True)
    assert stats.rows_read == 10
    assert conn.execute("SELECT COUNT(*) FROM bible_cross_refs").fetchone()[0] == 0
