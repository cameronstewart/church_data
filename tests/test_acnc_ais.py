"""Tests for the ACNC Annual Information Statement (AIS) loader."""

from __future__ import annotations

from pathlib import Path

from church_data import db
from church_data.discovery import acnc_ais

FIXTURE = Path(__file__).parent / "fixtures" / "acnc_ais_sample.csv"


def test_iter_ais_rows_parses_financials_and_states():
    rows = {r.abn: r for r in acnc_ais.iter_ais_rows(FIXTURE)}

    # Medium charity: full financials populated.
    medium = rows["12345678901"]
    assert medium.ais_year == 2023
    assert medium.charity_size == "Medium"
    assert medium.total_gross_income == 850000.0
    assert medium.total_revenue == 840500.0
    assert medium.donations_and_bequests == 420000.0
    assert medium.government_grants == 120000.0
    assert medium.total_expenses == 790300.0
    assert medium.employee_expenses == 480000.0
    assert medium.net_assets_liabilities == 210000.0
    assert medium.staff_full_time == 3
    assert medium.staff_part_time == 4
    assert medium.staff_casual == 2
    assert medium.staff_volunteers == 60
    assert medium.operates_nsw == 1
    assert medium.operates_vic == 0
    assert medium.main_activity == "Religious activities"
    assert medium.financial_report_type == "Special purpose"

    # Small charity: financials null (small charities don't have to report).
    small = rows["32345678903"]
    assert small.charity_size == "Small"
    assert small.total_revenue is None
    assert small.total_expenses is None
    assert small.staff_volunteers == 25


def test_iter_ais_rows_skips_rows_missing_abn_or_year():
    rows = list(acnc_ais.iter_ais_rows(FIXTURE))
    abns = [r.abn for r in rows]
    # Blank ABN row excluded, blank year row excluded.
    assert "" not in abns
    assert "11111111111" not in abns
    assert len(rows) == 4


def test_iter_ais_rows_year_arg_overrides_column():
    # Even for rows that have a year in the CSV, the arg wins.
    rows = list(acnc_ais.iter_ais_rows(FIXTURE, ais_year=2022))
    assert all(r.ais_year == 2022 for r in rows)
    # The row with blank year is now usable.
    assert len(rows) == 5


def test_import_ais_csv_upserts_and_is_idempotent(tmp_path):
    path = tmp_path / "ais.db"
    db.init_db(path)
    conn = db.connect(path)

    stats = acnc_ais.import_ais_csv(conn, FIXTURE)
    assert stats.rows_read == 4
    assert stats.inserted == 4
    assert stats.updated == 0

    # Re-import: all updates, no new inserts.
    stats2 = acnc_ais.import_ais_csv(conn, FIXTURE)
    assert stats2.inserted == 0
    assert stats2.updated == 4

    count = conn.execute("SELECT COUNT(*) FROM acnc_ais").fetchone()[0]
    assert count == 4


def test_import_ais_csv_religious_only_filter(tmp_path):
    path = tmp_path / "ais_filter.db"
    db.init_db(path)
    conn = db.connect(path)

    # Pre-seed a church with one of the ABNs from the fixture.
    conn.execute(
        "INSERT INTO churches (name, abn) VALUES (?, ?)",
        ("Test Church", "12345678901"),
    )
    conn.commit()

    abns = acnc_ais.load_religious_abns(conn)
    stats = acnc_ais.import_ais_csv(conn, FIXTURE, only_abns=abns)
    assert stats.rows_read == 4
    assert stats.rows_parsed == 1
    assert stats.inserted == 1

    abns_loaded = [r[0] for r in conn.execute("SELECT abn FROM acnc_ais")]
    assert abns_loaded == ["12345678901"]


def test_import_ais_csv_dry_run(tmp_path):
    path = tmp_path / "ais_dry.db"
    db.init_db(path)
    conn = db.connect(path)
    stats = acnc_ais.import_ais_csv(conn, FIXTURE, dry_run=True)
    assert stats.rows_read == 4
    count = conn.execute("SELECT COUNT(*) FROM acnc_ais").fetchone()[0]
    assert count == 0


def test_normalise_abn_zero_pads_and_strips():
    assert acnc_ais._normalise_abn("12 345 678 901") == "12345678901"
    assert acnc_ais._normalise_abn("345678901") == "00345678901"
    assert acnc_ais._normalise_abn("") is None
    assert acnc_ais._normalise_abn(None) is None
    # 12 digits is invalid.
    assert acnc_ais._normalise_abn("123456789012") is None


def test_schema_migration_adds_abn_and_postcode(tmp_path):
    """Running init_db on an older schema adds the new columns."""
    path = tmp_path / "old.db"
    # Simulate a pre-migration DB by creating churches without abn/postcode.
    import sqlite3
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE churches (id INTEGER PRIMARY KEY, name TEXT NOT NULL)"
        )
        conn.execute("INSERT INTO churches (name) VALUES ('Pre-migration')")

    db.init_db(path)

    with db.connect(path) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(churches)")}
        assert "abn" in cols
        assert "postcode" in cols
        # Existing row preserved.
        row = conn.execute("SELECT name FROM churches").fetchone()
        assert row["name"] == "Pre-migration"
