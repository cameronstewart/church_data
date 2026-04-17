"""Tests for Bible reference extraction."""

from __future__ import annotations

from church_data.extract import bible


def test_extracts_full_reference():
    refs = bible.extract("This week: Romans 8:28 and the Christian hope.")
    assert any(r.book == "Romans" and r.chapter == 8 and r.verse_start == 28 for r in refs)


def test_extracts_numbered_book_with_range():
    refs = bible.extract("Turn with me to 1 Corinthians 13:1-13.")
    cor = next((r for r in refs if r.book == "1 Corinthians"), None)
    assert cor is not None
    assert cor.chapter == 13
    assert cor.verse_start == 1
    assert cor.verse_end == 13


def test_extracts_chapter_only():
    refs = bible.extract("Genesis 1 - In the Beginning")
    assert any(r.book == "Genesis" and r.chapter == 1 and r.verse_start is None for r in refs)


def test_abbreviated_book():
    refs = bible.extract("Let's read Rom 12:1-2 tonight.")
    assert any(r.book == "Romans" and r.chapter == 12 for r in refs)


def test_ignores_non_reference_mentions():
    refs = bible.extract("John the Baptist stood alone in the wilderness.")
    # Should not interpret "John the" as "John 1" or similar.
    assert all(r.chapter != 1 or r.reference_text != "John 1" for r in refs) or not refs


def test_reference_text_formatting():
    refs = bible.extract("Romans 8:28")
    assert refs
    assert refs[0].reference_text == "Romans 8:28"
