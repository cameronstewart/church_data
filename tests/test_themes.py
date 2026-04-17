"""Tests for theme extraction against the seeded YAML taxonomy."""

from __future__ import annotations

from church_data.extract import themes


def _themes_for(text: str) -> list[str]:
    themes.load_taxonomy.cache_clear()
    return [t.theme for t in themes.extract(text, min_confidence=0.2)]


def test_identifies_prayer_theme():
    found = _themes_for("A sermon on prayer and intercession for the church.")
    assert "Prayer" in found


def test_identifies_grace_and_forgiveness():
    found = _themes_for("God's mercy and forgiveness bring us undeserved grace.")
    assert "Grace & Mercy" in found


def test_identifies_resurrection_for_easter():
    found = _themes_for("Easter morning: Jesus is risen from the empty tomb.")
    assert "Easter & Resurrection" in found


def test_returns_empty_for_unrelated_text():
    found = _themes_for("The weather today is mild with scattered clouds.")
    assert found == []
