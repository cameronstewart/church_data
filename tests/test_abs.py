"""Tests for ABS Census DataPack loaders (G14 religion, G13 language, POA→SA2)."""

from __future__ import annotations

from pathlib import Path

from church_data import db
from church_data.discovery import abs as abs_mod

FIX = Path(__file__).parent / "fixtures"
G14 = FIX / "abs_g14_poa_sample.csv"
G13 = FIX / "abs_g13_poa_sample.csv"
CONC = FIX / "abs_poa_sa2_concordance_sample.csv"


def test_religion_loader_writes_long_rows(tmp_path):
    path = tmp_path / "abs.db"
    db.init_db(path)
    conn = db.connect(path)

    stats = abs_mod.import_religion_csv(conn, G14, geography="POA")
    assert stats.rows_read == 4
    assert stats.rows_skipped_no_code == 1  # blank-code row
    # 3 POAs × 7 *_Persons columns (excluding Total_Persons and Male/Female) = 21
    assert stats.cells_written == 21

    row = conn.execute(
        "SELECT persons FROM abs_religion "
        "WHERE geography = 'POA' AND geography_code = '2150' "
        "  AND religion = 'christianity_anglican'"
    ).fetchone()
    assert row["persons"] == 3150

    # Male/Female columns must be skipped.
    count_gender = conn.execute(
        "SELECT COUNT(*) FROM abs_religion "
        "WHERE religion LIKE '%_males' OR religion LIKE '%_females'"
    ).fetchone()[0]
    assert count_gender == 0

    # Total_Persons column must be skipped.
    assert conn.execute(
        "SELECT COUNT(*) FROM abs_religion WHERE religion = 'total'"
    ).fetchone()[0] == 0


def test_religion_loader_strips_poa_prefix(tmp_path):
    """POA values sometimes come in as 'POA2150', sometimes as '2150'.

    The loader must normalise to the bare code so joins against
    ``churches.postcode`` (which stores just '2150') work."""
    path = tmp_path / "abs_prefix.db"
    db.init_db(path)
    conn = db.connect(path)

    abs_mod.import_religion_csv(conn, G14, geography="POA")
    # First row in fixture is 'POA2150' — must appear as '2150'.
    codes = {r[0] for r in conn.execute("SELECT DISTINCT geography_code FROM abs_religion")}
    assert "2150" in codes
    assert "POA2150" not in codes


def test_religion_loader_is_idempotent(tmp_path):
    path = tmp_path / "abs_re.db"
    db.init_db(path)
    conn = db.connect(path)

    first = abs_mod.import_religion_csv(conn, G14, geography="POA")
    second = abs_mod.import_religion_csv(conn, G14, geography="POA")
    assert first.cells_written == second.cells_written
    count = conn.execute("SELECT COUNT(*) FROM abs_religion").fetchone()[0]
    assert count == first.cells_written


def test_language_loader(tmp_path):
    path = tmp_path / "abs_lang.db"
    db.init_db(path)
    conn = db.connect(path)

    stats = abs_mod.import_language_csv(conn, G13, geography="POA")
    # 3 POAs × 6 language Persons columns (Total_Persons excluded) = 18
    assert stats.cells_written == 18

    row = conn.execute(
        "SELECT persons FROM abs_language "
        "WHERE geography_code = '2150' AND language = 'mandarin'"
    ).fetchone()
    assert row["persons"] == 1800


def test_concordance_loader_loads_weights(tmp_path):
    path = tmp_path / "abs_conc.db"
    db.init_db(path)
    conn = db.connect(path)

    stats = abs_mod.import_poa_sa2_concordance(conn, CONC)
    assert stats.cells_written == 4
    assert stats.rows_skipped_no_code == 1

    # POA 2150 splits 0.92/0.08 across two SA2s — the canonical reason
    # to keep the ratio column rather than snap to a single SA2.
    rows = conn.execute(
        "SELECT sa2_code, ratio FROM abs_poa_sa2 WHERE poa_code = '2150' "
        "ORDER BY ratio DESC"
    ).fetchall()
    assert [(r["sa2_code"], r["ratio"]) for r in rows] == [
        ("125011401", 0.92),
        ("125011402", 0.08),
    ]


def test_dry_run_writes_nothing(tmp_path):
    path = tmp_path / "abs_dry.db"
    db.init_db(path)
    conn = db.connect(path)

    stats = abs_mod.import_religion_csv(conn, G14, geography="POA", dry_run=True)
    assert stats.cells_written > 0
    count = conn.execute("SELECT COUNT(*) FROM abs_religion").fetchone()[0]
    assert count == 0


def test_unknown_geography_raises(tmp_path):
    path = tmp_path / "abs_geo.db"
    db.init_db(path)
    conn = db.connect(path)
    try:
        abs_mod.import_religion_csv(conn, G14, geography="MB")
    except ValueError as exc:
        assert "Unsupported geography" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_sample_enrichment_join_for_church(tmp_path):
    """End-to-end: a church with postcode joins to ABS religion totals."""
    path = tmp_path / "abs_join.db"
    db.init_db(path)
    conn = db.connect(path)

    # Seed a church with postcode 2150.
    conn.execute(
        "INSERT INTO churches (name, postcode, abn) VALUES (?, ?, ?)",
        ("Parramatta Anglican Church", "2150", "12345678901"),
    )
    conn.commit()

    abs_mod.import_religion_csv(conn, G14, geography="POA")

    row = conn.execute(
        """SELECT c.name, r.religion, r.persons
             FROM churches c
             JOIN abs_religion r ON r.geography = 'POA'
                                AND r.geography_code = c.postcode
            WHERE c.name = 'Parramatta Anglican Church'
              AND r.religion = 'christianity_anglican'"""
    ).fetchone()
    assert row is not None
    assert row["persons"] == 3150
