"""Heuristic parsing of sermon titles for series, episode and preacher.

Many church feeds do not populate the iTunes ``<itunes:episode>``,
``<itunes:season>`` or per-item ``<itunes:author>`` tags, but express the
same information in the title itself, e.g.::

    "Romans Pt 3: Grace and Peace"
    "Week 5 - Faith in Trials"
    "All Things for Good (Rev John Smith)"
    "The Gospel of John by Pastor Jane Doe"

This module applies a small, conservative set of regex rules to extract
what it can. Anything ambiguous is left as ``None`` rather than guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


# ---------------------------------------------------------------------------
# Series + episode detection
# ---------------------------------------------------------------------------

# Matches a part marker anywhere in the title. The `prefix` group captures
# everything before the marker, which is our series candidate.
_PART_MARKER = re.compile(
    r"""
    ^
    (?P<prefix>.*?)                                      # everything before marker
    (?:^|(?<=[\s\-\u2013\u2014:|(]))                     # boundary
    (?:
        (?:Pt\.?|Part|Week|Session)\s*[:#]?\s*(?P<num1>\d+)
        |
        \#(?P<num2>\d+)
    )
    \b
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Leading/trailing punctuation we strip from a series-name candidate.
_TRIM_EDGES = re.compile(r"^[\s\-\u2013\u2014:|()]+|[\s\-\u2013\u2014:|()]+$")

# Heuristic for "looks like a scripture reference": a (possibly numbered) book
# followed by a chapter digit. Used to reject things like "Romans 8" as a
# series name when the title is really a passage reference.
_SCRIPTURE_LIKE = re.compile(r"^\s*\d?\s*[A-Z][a-zA-Z]+\s+\d")


# ---------------------------------------------------------------------------
# Preacher detection
# ---------------------------------------------------------------------------

_HONORIFIC = (
    r"(?:Rev\.?|Reverend|Pastor|Ps\.?|Pr\.?|Dr\.?|Fr\.?|"
    r"Bishop|Bp\.?|Archbishop|Deacon|Elder|Minister)"
)
_NAME_WORD = r"[A-Z][a-zA-Z'\-]+"
_NAME = rf"(?:{_HONORIFIC}\s+)?{_NAME_WORD}(?:\s+{_NAME_WORD}){{1,3}}"

# "Title ... by Pastor John Smith" at end of string.
_BY_SUFFIX = re.compile(rf"\b[Bb]y\s+(?P<name>{_NAME})\s*\.?\s*$")

# "(Rev Jane Doe)" parenthesised — requires an honorific to reduce false
# positives from bracketed subtitles.
_PAREN_PREACHER = re.compile(
    rf"\(\s*(?P<name>{_HONORIFIC}\.?\s+{_NAME_WORD}(?:\s+{_NAME_WORD}){{0,3}})\s*\)",
    re.IGNORECASE,
)


@dataclass
class TitleInfo:
    preacher: Optional[str] = None
    series_name: Optional[str] = None
    episode_number: Optional[int] = None


def parse_title(title: str) -> TitleInfo:
    """Extract series name, episode number and preacher from a sermon title."""
    info = TitleInfo()
    if not title:
        return info

    match = _PART_MARKER.match(title)
    if match:
        num_raw = match.group("num1") or match.group("num2")
        if num_raw:
            info.episode_number = int(num_raw)
            prefix = match.group("prefix") or ""
            series_candidate = _TRIM_EDGES.sub("", prefix).strip()
            if series_candidate and not _SCRIPTURE_LIKE.match(series_candidate):
                info.series_name = series_candidate

    m = _BY_SUFFIX.search(title)
    if m:
        info.preacher = m.group("name").strip()
    else:
        m = _PAREN_PREACHER.search(title)
        if m:
            info.preacher = m.group("name").strip()

    return info
