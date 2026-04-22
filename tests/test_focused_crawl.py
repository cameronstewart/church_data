"""Tests for focused-crawl URL classification and candidate selection."""

from __future__ import annotations

from church_data.crawl import focused


def test_classify_maps_sermon_paths():
    assert focused.classify("https://example.org/sermons/") == "sermons"
    assert focused.classify("https://example.org/messages") == "sermons"
    assert focused.classify("https://example.org/teaching/recent") == "sermons"
    assert focused.classify("https://example.org/listen") == "sermons"


def test_classify_maps_beliefs_paths():
    assert focused.classify("https://example.org/beliefs/") == "beliefs"
    assert focused.classify("https://example.org/what-we-believe") == "beliefs"
    assert focused.classify("https://example.org/statement-of-faith") == "beliefs"


def test_classify_maps_staff_paths():
    assert focused.classify("https://example.org/staff") == "staff"
    assert focused.classify("https://example.org/our-team") == "staff"
    assert focused.classify("https://example.org/pastors") == "staff"


def test_classify_maps_governance_paths():
    assert focused.classify("https://example.org/elders") == "governance"
    assert focused.classify("https://example.org/constitution") == "governance"
    assert focused.classify("https://example.org/board-of-trustees") == "governance"


def test_classify_returns_none_for_dead_ends():
    # /calendar is in _DEAD_END_PATH_PATTERNS
    assert focused.classify("https://example.org/calendar/june") is None
    assert focused.classify("https://example.org/events/easter") is None


def test_classify_returns_none_for_unrelated_paths():
    assert focused.classify("https://example.org/privacy") is None
    assert focused.classify("https://example.org/contact") is None


def test_per_category_caps():
    # Each category has a cap; only the first N matching URLs are kept.
    sermon_paths = [f"https://example.org/sermons/{i}" for i in range(50)]
    per_category = {"sermons": []}
    cap = focused.CATEGORY_PATTERNS["sermons"][1]
    for url in sermon_paths:
        if focused.classify(url) == "sermons" and len(per_category["sermons"]) < cap:
            per_category["sermons"].append(url)
    assert len(per_category["sermons"]) == cap


def test_domain_slug_strips_scheme_and_www():
    assert focused.domain_slug("https://www.balgowlahanglican.com.au/") == (
        "balgowlahanglican.com.au"
    )
    assert focused.domain_slug("http://example.org") == "example.org"
    assert focused.domain_slug("example.org/sermons") == "site"  # no scheme, no host parsed


def test_domain_slug_handles_ports_and_userinfo():
    assert focused.domain_slug("https://admin:pw@cms.example.org:8080/") == (
        "cms.example.org"
    )
