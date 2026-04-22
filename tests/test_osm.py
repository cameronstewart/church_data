"""Tests for the OSM Overpass importer (Workstream 3)."""

from __future__ import annotations

import json
from pathlib import Path

from church_data import db
from church_data.discovery import osm


FIXTURE = Path(__file__).parent / "fixtures" / "osm_sample.json"


def _load_fixture_elements() -> list[dict]:
    with FIXTURE.open() as fh:
        return list(json.load(fh).get("elements", []))


def test_parse_elements_keeps_christian_skips_other_religions():
    records = osm.parse_elements(_load_fixture_elements())
    names = [r["name"] for r in records]
    assert "St Andrew's Cathedral" in names
    assert "St Patrick's Cathedral Melbourne" in names
    assert "Brisbane Baptist Tabernacle" in names
    # Mosque and the unnamed Perth entry should not appear.
    assert "Some Mosque" not in names
    assert not any(r["name"] == "" for r in records)


def test_parse_elements_extracts_center_for_ways():
    records = {r["name"]: r for r in osm.parse_elements(_load_fixture_elements())}
    melb = records["St Patrick's Cathedral Melbourne"]
    assert melb["lat"] == -37.8136
    assert melb["lon"] == 144.9631


def test_parse_elements_normalises_website_and_denomination():
    records = {r["name"]: r for r in osm.parse_elements(_load_fixture_elements())}
    melb = records["St Patrick's Cathedral Melbourne"]
    assert melb["website"] == "https://cam.org.au"
    assert melb["denomination"] == "Roman Catholic"


def test_import_osm_upserts_rows(tmp_path, monkeypatch):
    path = tmp_path / "osm.db"
    db.init_db(path)
    conn = db.connect(path)

    elements = _load_fixture_elements()

    def fake_fetch(state, **kwargs):
        # Return all fixture elements only for NSW to avoid double-counting.
        return elements if state == "NSW" else []

    monkeypatch.setattr(osm, "fetch_state", fake_fetch)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)

    stats = osm.import_osm(conn, states=["NSW", "VIC"])

    assert stats.states_queried == 2
    assert stats.inserted == 3  # three Christian named elements

    rows = conn.execute(
        "SELECT name, feed_type, import_source, triage_notes FROM churches ORDER BY name"
    ).fetchall()
    names = [r["name"] for r in rows]
    assert "St Andrew's Cathedral" in names
    for r in rows:
        assert r["feed_type"] == "metadata_only"
        assert r["import_source"] == "osm"
        assert r["triage_notes"] in {"osm", "osm:no-website"}


def test_import_osm_respects_existing_feed_type(tmp_path, monkeypatch):
    path = tmp_path / "osm_keep.db"
    db.init_db(path)
    conn = db.connect(path)

    conn.execute(
        "INSERT INTO churches (name, city, state, feed_type, rss_feed_url) "
        "VALUES (?, ?, ?, 'australian_church', 'https://sy/feed')",
        ("St Andrew's Cathedral", "Sydney", "NSW"),
    )
    conn.commit()

    elements = _load_fixture_elements()

    def fake_fetch(state, **kwargs):
        return elements if state == "NSW" else []

    monkeypatch.setattr(osm, "fetch_state", fake_fetch)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)

    osm.import_osm(conn, states=["NSW"])

    row = conn.execute(
        "SELECT feed_type, import_source FROM churches WHERE name = ?",
        ("St Andrew's Cathedral",),
    ).fetchone()
    assert row["feed_type"] == "australian_church"
    assert row["import_source"] == "osm"
