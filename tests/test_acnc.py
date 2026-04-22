"""Tests for the ACNC religious-charity CSV importer (Workstream 3)."""

from __future__ import annotations

from pathlib import Path

from church_data import db
from church_data.discovery import acnc

FIXTURE = Path(__file__).parent / "fixtures" / "acnc_sample.csv"


def test_iter_religious_rows_filters_non_religious_and_non_au():
    rows = list(acnc.iter_religious_rows(FIXTURE))
    names = [r.name for r in rows]
    # Religious + AU rows kept
    assert "Parramatta Anglican Church" in names
    assert "St Luke's Catholic Parish Hobart" in names
    assert "Bendigo Lutheran Fellowship" in names
    assert "Perth Christian Centre" in names  # qualified by subtype boolean
    # Non-religious rows rejected
    assert "Generic Op Shop Inc" not in names
    assert "Sacred Heart Mission Inc" not in names
    # Non-Australian row rejected
    assert "American Gospel Outreach" not in names


def test_iter_religious_rows_normalises_state_names():
    rows = {r.name: r for r in acnc.iter_religious_rows(FIXTURE)}
    assert rows["Parramatta Anglican Church"].state == "NSW"
    assert rows["Bendigo Lutheran Fellowship"].state == "VIC"
    assert rows["Perth Christian Centre"].state == "WA"


def test_iter_religious_rows_normalises_websites_preserved_as_is():
    rows = {r.name: r for r in acnc.iter_religious_rows(FIXTURE)}
    assert rows["Parramatta Anglican Church"].website == "https://parraanglican.org.au"
    # Note: iter_ doesn't normalise http->https; import does.
    assert rows["St Luke's Catholic Parish Hobart"].website == "http://stlukeshobart.org.au"
    # Missing websites surface as None
    assert rows["Bendigo Lutheran Fellowship"].website is None


def test_import_acnc_csv_inserts_metadata_only_rows(tmp_path):
    path = tmp_path / "acnc.db"
    db.init_db(path)
    conn = db.connect(path)

    stats = acnc.import_acnc_csv(conn, FIXTURE)

    assert stats.rows_read == 4  # religious AU rows only
    assert stats.inserted == 4
    assert stats.updated == 0

    rows = conn.execute(
        "SELECT name, feed_type, import_source, triage_notes, website FROM churches "
        "ORDER BY name"
    ).fetchall()
    names = [r["name"] for r in rows]
    assert "Parramatta Anglican Church" in names
    for r in rows:
        assert r["feed_type"] == "metadata_only"
        assert r["import_source"] == "acnc"
        if r["website"] is None:
            assert r["triage_notes"] == "acnc:no-website"
        else:
            assert r["triage_notes"] == "acnc"


def test_import_acnc_csv_state_filter(tmp_path):
    path = tmp_path / "acnc_state.db"
    db.init_db(path)
    conn = db.connect(path)

    stats = acnc.import_acnc_csv(conn, FIXTURE, state="NSW")
    assert stats.rows_matched == 1
    names = [r["name"] for r in conn.execute("SELECT name FROM churches")]
    assert names == ["Parramatta Anglican Church"]


def test_import_acnc_csv_preserves_existing_australian_church(tmp_path):
    path = tmp_path / "acnc_keep.db"
    db.init_db(path)
    conn = db.connect(path)

    # Pre-seed a curated australian_church row.
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO churches (name, city, state, website, feed_type, rss_feed_url) "
        "VALUES (?, ?, ?, ?, 'australian_church', 'https://example/feed')",
        ("Parramatta Anglican Church", "Parramatta", "NSW", "https://parraanglican.org.au"),
    )
    conn.commit()

    stats = acnc.import_acnc_csv(conn, FIXTURE)
    assert stats.updated >= 1

    row = conn.execute(
        "SELECT feed_type, import_source FROM churches WHERE name = ?",
        ("Parramatta Anglican Church",),
    ).fetchone()
    # Do NOT regress to metadata_only.
    assert row["feed_type"] == "australian_church"
    assert row["import_source"] == "acnc"


def test_import_acnc_csv_persists_abn_and_postcode(tmp_path):
    path = tmp_path / "acnc_abn.db"
    db.init_db(path)
    conn = db.connect(path)

    acnc.import_acnc_csv(conn, FIXTURE)
    row = conn.execute(
        "SELECT abn, postcode FROM churches WHERE name = ?",
        ("Parramatta Anglican Church",),
    ).fetchone()
    # ABN from fixture: 12345678901 → zero-padded to 11 chars.
    assert row["abn"] == "12345678901"
    assert row["postcode"] == "2150"


def test_import_acnc_csv_populates_legal_name(tmp_path):
    """ACNC import writes the charity name to legal_name on fresh inserts."""
    path = tmp_path / "acnc_legal.db"
    db.init_db(path)
    conn = db.connect(path)

    acnc.import_acnc_csv(conn, FIXTURE)
    row = conn.execute(
        "SELECT name, legal_name FROM churches WHERE name = 'Parramatta Anglican Church'"
    ).fetchone()
    assert row["legal_name"] == "Parramatta Anglican Church"
    assert row["name"] == "Parramatta Anglican Church"


def test_import_acnc_csv_preserves_curated_display_name(tmp_path):
    """Re-importing must not clobber a manually-curated display name; the
    ACNC legal name is kept in legal_name."""
    path = tmp_path / "acnc_curated.db"
    db.init_db(path)
    conn = db.connect(path)

    # First import seeds name = legal_name = ACNC form.
    acnc.import_acnc_csv(conn, FIXTURE)
    # Operator renames the display name to the church's preferred form.
    conn.execute(
        "UPDATE churches SET name = ? WHERE legal_name = ?",
        ("Parramatta Anglicans", "Parramatta Anglican Church"),
    )
    conn.commit()

    # Re-import must not overwrite the curated display name.
    acnc.import_acnc_csv(conn, FIXTURE)
    row = conn.execute(
        "SELECT name, legal_name FROM churches WHERE legal_name = 'Parramatta Anglican Church'"
    ).fetchone()
    assert row["name"] == "Parramatta Anglicans"
    assert row["legal_name"] == "Parramatta Anglican Church"


def test_import_acnc_csv_matches_existing_by_legal_name(tmp_path):
    """If an operator has renamed name but the ACNC legal_name is retained,
    re-import matches on legal_name rather than creating a duplicate."""
    path = tmp_path / "acnc_legal_match.db"
    db.init_db(path)
    conn = db.connect(path)

    acnc.import_acnc_csv(conn, FIXTURE)
    # Rename display; clear the ABN to force the name/legal_name fallback.
    conn.execute(
        "UPDATE churches SET name = ?, abn = NULL "
        "WHERE legal_name = 'Parramatta Anglican Church'",
        ("Parramatta Anglicans",),
    )
    conn.commit()
    before = conn.execute("SELECT COUNT(*) FROM churches").fetchone()[0]

    acnc.import_acnc_csv(conn, FIXTURE)
    after = conn.execute("SELECT COUNT(*) FROM churches").fetchone()[0]
    assert after == before  # matched by legal_name, no duplicate


def test_import_acnc_csv_matches_existing_by_abn(tmp_path):
    """A second import updates by ABN, not by name+city."""
    path = tmp_path / "acnc_abn_match.db"
    db.init_db(path)
    conn = db.connect(path)

    # First import populates the ABN.
    acnc.import_acnc_csv(conn, FIXTURE)
    first_count = conn.execute("SELECT COUNT(*) FROM churches").fetchone()[0]

    # Simulate a register where the name has been re-spelled: pretend the
    # previous run left a slightly different name. Re-import must still
    # match by ABN and not create a duplicate.
    conn.execute(
        "UPDATE churches SET name = 'Parramatta Anglican Parish' "
        "WHERE abn = '12345678901'"
    )
    conn.commit()

    stats = acnc.import_acnc_csv(conn, FIXTURE)
    assert stats.updated >= 1
    second_count = conn.execute("SELECT COUNT(*) FROM churches").fetchone()[0]
    assert second_count == first_count  # no duplicate row created


def test_import_acnc_csv_dry_run_does_not_write(tmp_path):
    path = tmp_path / "acnc_dry.db"
    db.init_db(path)
    conn = db.connect(path)
    stats = acnc.import_acnc_csv(conn, FIXTURE, dry_run=True)
    assert stats.rows_read == 4
    count = conn.execute("SELECT COUNT(*) FROM churches").fetchone()[0]
    assert count == 0
