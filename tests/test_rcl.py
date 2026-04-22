"""Tests for Vanderbilt RCL lectionary loader."""

from __future__ import annotations

from pathlib import Path

from church_data import db
from church_data.discovery import rcl

FIX = Path(__file__).parent / "fixtures"
RCL_CSV = FIX / "rcl_sample.csv"


def test_rcl_loader_writes_readings(tmp_path):
    path = tmp_path / "rcl.db"
    db.init_db(path)
    conn = db.connect(path)

    stats = rcl.load_rcl_csv(conn, RCL_CSV, cycle_year="A")

    # 4 Sundays × 4 readings = 16 rows expected. Blank trailing row read but
    # skipped via rows_skipped_no_day.
    assert stats.rows_read == 5
    assert stats.rows_skipped_no_day == 1
    assert stats.readings_written == 16
    # Every cell should parse with extract.bible -- sample uses clean refs.
    assert stats.readings_unparseable == 0

    # Spot check: Advent 1, Gospel = Matthew 24:36-44
    row = conn.execute(
        "SELECT book, chapter, verse_start, verse_end, reference_text "
        "FROM rcl_readings "
        "WHERE cycle_year='A' AND liturgical_date='Advent 1' AND reading_order=4"
    ).fetchone()
    assert row["book"] == "Matthew"
    assert row["chapter"] == 24
    assert row["verse_start"] == 36
    assert row["verse_end"] == 44
    assert "Matthew 24:36-44" in row["reference_text"]


def test_rcl_loader_records_calendar_and_season(tmp_path):
    path = tmp_path / "rcl.db"
    db.init_db(path)
    conn = db.connect(path)

    rcl.load_rcl_csv(conn, RCL_CSV, cycle_year="A")

    row = conn.execute(
        "SELECT calendar_date, season FROM rcl_readings "
        "WHERE liturgical_date='Easter Day' AND reading_order=1"
    ).fetchone()
    assert row["calendar_date"] == "2026-04-05"
    assert row["season"] == "easter"


def test_rcl_loader_idempotent(tmp_path):
    path = tmp_path / "rcl.db"
    db.init_db(path)
    conn = db.connect(path)

    rcl.load_rcl_csv(conn, RCL_CSV, cycle_year="A")
    first = conn.execute("SELECT COUNT(*) FROM rcl_readings").fetchone()[0]
    rcl.load_rcl_csv(conn, RCL_CSV, cycle_year="A")
    second = conn.execute("SELECT COUNT(*) FROM rcl_readings").fetchone()[0]

    assert first == second == 16


def test_rcl_loader_rejects_invalid_cycle(tmp_path):
    path = tmp_path / "rcl.db"
    db.init_db(path)
    conn = db.connect(path)

    try:
        rcl.load_rcl_csv(conn, RCL_CSV, cycle_year="Z")
    except ValueError as exc:
        assert "cycle_year" in str(exc)
    else:
        raise AssertionError("Expected ValueError for invalid cycle")


def test_rcl_loader_ignores_prayer_and_art_columns(tmp_path):
    """Confirm that Art and Prayer CSV columns do not land anywhere."""
    path = tmp_path / "rcl.db"
    db.init_db(path)
    conn = db.connect(path)

    rcl.load_rcl_csv(conn, RCL_CSV, cycle_year="A")

    # Reference text only holds the reading cell, not Art or Prayer.
    rows = conn.execute(
        "SELECT reference_text FROM rcl_readings"
    ).fetchall()
    for row in rows:
        txt = row["reference_text"]
        assert "http://" not in txt
        assert "Stir up" not in txt
        assert "Gracious God" not in txt
