"""Tests for heuristic sermon-title parsing."""

from __future__ import annotations

from church_data.extract.title import parse_title


def test_series_and_episode_from_pt_marker():
    info = parse_title("Romans Pt 3: Grace and Peace")
    assert info.series_name == "Romans"
    assert info.episode_number == 3


def test_series_and_episode_with_separator():
    info = parse_title("Romans - Part 3 - Grace and Peace")
    assert info.series_name == "Romans"
    assert info.episode_number == 3


def test_hash_episode_marker():
    info = parse_title("The Kingdom #7 - Blessed are the Meek")
    assert info.series_name == "The Kingdom"
    assert info.episode_number == 7


def test_week_marker_without_series():
    info = parse_title("Week 5: Faith in Trials")
    assert info.series_name is None
    assert info.episode_number == 5


def test_scripture_prefix_not_treated_as_series():
    # "Romans 8:28" is a passage reference, not a series name.
    info = parse_title("Romans 8:28 - All Things for Good")
    assert info.series_name is None
    assert info.episode_number is None


def test_preacher_from_by_suffix():
    info = parse_title("Trust in God by Pastor John Smith")
    assert info.preacher == "Pastor John Smith"


def test_preacher_from_parenthesised_honorific():
    info = parse_title("All Things for Good (Rev Jane Doe)")
    assert info.preacher == "Rev Jane Doe"


def test_plain_bracketed_subtitle_not_mistaken_for_preacher():
    # No honorific inside the parens, so it should not be extracted.
    info = parse_title("Grace and Peace (Morning Service)")
    assert info.preacher is None


def test_combined_series_and_preacher():
    info = parse_title("Romans Pt 3: Grace by Pastor Jane Doe")
    assert info.series_name == "Romans"
    assert info.episode_number == 3
    assert info.preacher == "Pastor Jane Doe"


def test_empty_title():
    info = parse_title("")
    assert info.preacher is None
    assert info.series_name is None
    assert info.episode_number is None
