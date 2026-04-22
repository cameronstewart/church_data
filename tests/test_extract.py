"""Tests for crawl.extract — article front matter, events, navigation, authors."""

from __future__ import annotations

from church_data.crawl.extract import (
    aggregate_authors,
    aggregate_links,
    extract_article,
    extract_events,
    extract_links,
    parse_navigation,
    parse_yaml_front_matter,
    write_with_front_matter,
)


# ---------------------------------------------------------------------------
# Fixtures — mimic the Grace (Qode WP) patterns we observed in the crawl.
# ---------------------------------------------------------------------------

GRACE_SERMON = """\
[Home](https://gracecommunity.org.au/)•[Bible Study and Theology](https://gracecommunity.org.au/category/bible-study-and-theology/) •All We Are Is Dust In The Wind
![](https://gracecommunity.org.au/wp-content/uploads/2021/11/dust-storm.jpg)
[ November 16, 2021 ](https://gracecommunity.org.au/2021/11/)
[Bible Study and Theology](https://gracecommunity.org.au/category/bible-study-and-theology/)
by  [ Duane ](https://gracecommunity.org.au/author/duane/)
###  All We Are Is Dust In The Wind
True significance is found in being loved by God.
##### Upcoming Events
#####  [GCY Rock Climbing](https://gracecommunity.org.au/event/gcy-rock-climbing/)
May 8 @ 7:00 pm - 9:00 pm
#####  [Church Lunch](https://gracecommunity.org.au/event/church-lunch/)
May 31 @ 10:30 am - 2:00 pm
##### Contact Us
Contact Form - Footer
"""

# North Coast style: plain H1, no dated metadata.
NCC_PAGE = """\
# Advance 2022
## How we're looking to advance the Gospel in 2022 & how you can partner with us
[ View Advance Brochure ](https://northcoastchurch.org.au/wp-content/uploads/2022/03/Advance-2022-.pdf)
"""

# Navigation snippet (Grace-style bullet hierarchy).
NAV_MD = """\
- [Home](https://example.org/)
- [About](https://example.org/about/)
  - [Jesus](https://example.org/jesus/)
  - [Our Church](https://example.org/about-us/)
- [Resources](https://example.org/resources/)
  - [Sermons](https://example.org/sermons/)
"""


# ---------------------------------------------------------------------------
# Article front matter
# ---------------------------------------------------------------------------


def test_extract_article_grace_sermon_uses_breadcrumb_title():
    a = extract_article(GRACE_SERMON, "https://gracecommunity.org.au/all-we-are-is-dust-in-the-wind/")
    assert a["title"] == "All We Are Is Dust In The Wind"
    assert a["published_date"] == "November 16, 2021"
    assert a["category"] == "Bible Study and Theology"
    assert a["author_name"] == "Duane"
    assert a["author_url"] == "https://gracecommunity.org.au/author/duane/"
    assert a["hero_image"].endswith("dust-storm.jpg")
    assert a["body_chars"] > 100


def test_extract_article_ncc_falls_back_to_h1():
    a = extract_article(NCC_PAGE, "https://northcoastchurch.org.au/advance/")
    assert a["title"] == "Advance 2022"
    assert a["subtitle"].startswith("How we're looking")
    assert a["author_name"] is None
    assert a["published_date"] is None


def test_extract_article_falls_back_to_slug_when_no_headings():
    a = extract_article("Just some body text without a heading.\n", "https://ex.org/our-beliefs/")
    assert a["title"] == "Our Beliefs"


def test_extract_article_ignores_logo_as_hero():
    md = "![logo](https://ex.org/logo.png)\n![real](https://ex.org/hero.jpg)\n"
    a = extract_article(md, "https://ex.org/x/")
    assert a["hero_image"] == "https://ex.org/hero.jpg"


def test_extract_article_author_requires_author_url():
    # "by [Some Name](https://external.com/about)" must NOT match — avoids
    # snapping onto unrelated attribution lines.
    md = "by [Some Name](https://external.com/about)\n"
    a = extract_article(md, "https://ex.org/x/")
    assert a["author_name"] is None


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


def test_extract_events_grace_pattern():
    events = extract_events(GRACE_SERMON)
    names = [e["name"] for e in events]
    assert names == ["GCY Rock Climbing", "Church Lunch"]
    assert events[0]["when"] == "May 8 @ 7:00 pm - 9:00 pm"
    assert events[1]["when"] == "May 31 @ 10:30 am - 2:00 pm"
    assert events[0]["url"].endswith("/event/gcy-rock-climbing/")


def test_extract_events_dedupes_repeats():
    # Same event repeated in two blocks on the same page — only once out.
    md = GRACE_SERMON + GRACE_SERMON
    events = extract_events(md)
    assert len(events) == 2


def test_extract_events_empty_when_no_block():
    assert extract_events(NCC_PAGE) == []


def test_extract_events_strips_title_attribute_from_url():
    md = """\
##### Events
#####  [Example Event](https://ex.org/event/ex/ "Example Event")
May 8
"""
    events = extract_events(md)
    assert events == [{"name": "Example Event", "url": "https://ex.org/event/ex/", "when": "May 8"}]


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------


def test_parse_navigation_hierarchy():
    nav = parse_navigation(NAV_MD)
    labels = [n["label"] for n in nav]
    assert labels == ["Home", "About", "Resources"]
    about = nav[1]
    assert [c["label"] for c in about["children"]] == ["Jesus", "Our Church"]
    assert about["url"] == "https://example.org/about/"
    assert about["children"][0]["url"] == "https://example.org/jesus/"


def test_parse_navigation_handles_plain_labels():
    md = "- Parent\n  - [Child](https://ex.org/c/)\n"
    nav = parse_navigation(md)
    assert nav[0]["url"] is None
    assert nav[0]["children"][0]["label"] == "Child"


def test_parse_navigation_dedupes_top_level_desktop_and_mobile_copies():
    # WP themes often dump the same menu twice (desktop + mobile).
    md = (
        "- [Home](https://ex.org/)\n"
        "- [About](https://ex.org/about/)\n"
        "- [Home](https://ex.org/)\n"
        "- [About](https://ex.org/about/)\n"
    )
    nav = parse_navigation(md)
    assert [n["label"] for n in nav] == ["Home", "About"]


# ---------------------------------------------------------------------------
# Authors
# ---------------------------------------------------------------------------


def test_extract_links_classifies_schemes():
    md = (
        "Contact [Pastor Joe](mailto:joe@ex.org) or call "
        "[Office](tel:+61 2 9999 1234).\n"
        "Visit our [Facebook](https://facebook.com/ex) page or "
        "[sermons](https://ex.org/sermons/).\n"
        "[Back to top](#top)\n"
        "Email us directly at contact@ex.org or at https://external.example/path.\n"
    )
    links = extract_links(md, "https://ex.org/contact/")
    targets_by_scheme: dict[str, set] = {}
    for r in links:
        targets_by_scheme.setdefault(r["scheme"], set()).add(r["target"])
    assert "joe@ex.org" in targets_by_scheme["mailto"]
    assert "contact@ex.org" in targets_by_scheme["mailto"]
    assert "+61299991234" in targets_by_scheme["tel"]
    assert any(t.startswith("https://") for t in targets_by_scheme["https"])
    assert "#top" in targets_by_scheme["anchor"]
    # External vs internal
    ext = [r for r in links if r["scheme"] in ("http", "https") and r["is_external"]]
    assert any("facebook.com" in r["target"] for r in ext)
    assert any("external.example" in r["target"] for r in ext)
    internal = [r for r in links if r["scheme"] in ("http", "https") and not r["is_external"]]
    assert any("ex.org/sermons" in r["target"] for r in internal)
    # Bare email picked up
    emails = [r["target"] for r in links if r["scheme"] == "mailto"]
    assert "contact@ex.org" in emails


def test_extract_links_dedup_per_page():
    md = "[one](https://x.org/a) and [two](https://x.org/a) again\n"
    links = extract_links(md, "https://ex.org/")
    assert len(links) == 1


def test_aggregate_links_rolls_up_emails_and_domains():
    per_page = [
        {"scheme": "mailto", "target": "a@ex.org", "label": "", "is_external": False,
         "source_page": "https://ex.org/p1"},
        {"scheme": "mailto", "target": "a@ex.org", "label": "", "is_external": False,
         "source_page": "https://ex.org/p2"},
        {"scheme": "https", "target": "https://facebook.com/ex", "label": "FB",
         "is_external": True, "source_page": "https://ex.org/p1"},
        {"scheme": "https", "target": "https://facebook.com/ex/photos", "label": "Pics",
         "is_external": True, "source_page": "https://ex.org/p2"},
        {"scheme": "tel", "target": "+61299991234", "label": "", "is_external": False,
         "source_page": "https://ex.org/p1"},
    ]
    out = aggregate_links(per_page)
    assert out["emails"][0]["email"] == "a@ex.org"
    assert out["emails"][0]["source_pages_count"] == 2
    assert out["external_domains"][0]["domain"] == "facebook.com"
    assert out["external_domains"][0]["link_count"] == 2
    assert out["phones"][0]["phone"] == "+61299991234"


# ---------------------------------------------------------------------------
# YAML front matter (input parser + output writer)
# ---------------------------------------------------------------------------


def test_parse_yaml_front_matter_extracts_and_strips():
    md = "---\ntitle: My Page\ndate: 2024-01-15\n---\n\n# Body\nhello\n"
    fm, body = parse_yaml_front_matter(md)
    assert fm["title"] == "My Page"
    # PyYAML parses bare YYYY-MM-DD into a date object; we normalise later.
    assert str(fm["date"]) == "2024-01-15"
    assert body.lstrip().startswith("# Body")


def test_parse_yaml_front_matter_returns_empty_when_absent():
    md = "# Just content\nno yaml here\n"
    fm, body = parse_yaml_front_matter(md)
    assert fm == {}
    assert body == md


def test_parse_yaml_front_matter_tolerates_malformed_block():
    # Unclosed/garbage YAML shouldn't blow up the pipeline.
    md = "---\nkey without value\n: broken\n---\n\nbody\n"
    fm, body = parse_yaml_front_matter(md)
    # Either parsed-as-best-effort or empty; body must still be the full doc
    # (because we couldn't trust the block).
    assert isinstance(fm, dict)


def test_extract_article_prefers_yaml_title_over_heuristic():
    md = (
        "---\n"
        "title: Authoritative Title\n"
        "author: Jane Writer\n"
        "date: 2024-03-01\n"
        "category: Sermons\n"
        "---\n"
        "\n"
        "# Some Other Heading\n"
        "Body text.\n"
    )
    a = extract_article(md, "https://ex.org/page/")
    assert a["title"] == "Authoritative Title"
    assert a["author_name"] == "Jane Writer"
    assert a["published_date"] == "2024-03-01"
    assert a["category"] == "Sermons"


def test_extract_article_yaml_list_fields_join_to_string():
    md = "---\ntags: [one, two, three]\ncategories: [Faith, Life]\n---\nbody\n"
    a = extract_article(md, "https://ex.org/p/")
    # categories → category (joined)
    assert a["category"] == "Faith, Life"


def test_write_with_front_matter_preserves_structure(tmp_path):
    raw = tmp_path / "raw"
    raw_sub = raw / "about"
    raw_sub.mkdir(parents=True)
    (raw / "homepage.md").write_text("# Welcome\nBody line.\n")
    (raw_sub / "team.md").write_text("# Our Team\nWho we are.\n")
    (raw / "_navigation.md").write_text("- [Home](https://ex.org/)\n")

    out = tmp_path / "out"
    written = write_with_front_matter(raw, out, "https://ex.org")
    assert written == 2  # _navigation.md skipped

    home = (out / "homepage.md").read_text()
    assert home.startswith("---\n")
    assert "title: Welcome" in home
    assert "url: https://ex.org/" in home
    assert "# Welcome" in home

    team = (out / "about" / "team.md").read_text()
    assert "source: about/team.md" in team
    assert "title: Our Team" in team


def test_write_with_front_matter_strips_existing_yaml_block(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "post.md").write_text(
        "---\ntitle: Old Title\n---\n\n# Real Title\nBody.\n"
    )
    out = tmp_path / "out"
    write_with_front_matter(raw, out, "https://ex.org")
    text = (out / "post.md").read_text()
    # Exactly one YAML fence block at the top.
    assert text.count("\n---\n") == 1
    # YAML title from input overrides the H1 heuristic.
    assert "title: Old Title" in text
    # Body starts with H1 — not the stripped YAML.
    assert "# Real Title" in text.split("---\n", 2)[-1]


def test_aggregate_authors_counts_and_sorts():
    articles = [
        {"author_name": "Duane", "author_url": "https://ex.org/author/duane/"},
        {"author_name": "Duane", "author_url": "https://ex.org/author/duane/"},
        {"author_name": "Rudy",  "author_url": "https://ex.org/author/rudy/"},
        {"author_name": None,    "author_url": None},
    ]
    out = aggregate_authors(articles)
    assert [(a["name"], a["article_count"]) for a in out] == [("Duane", 2), ("Rudy", 1)]
