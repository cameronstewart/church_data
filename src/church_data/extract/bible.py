"""Extract Bible references from free text.

Uses `pythonbible` for canonical book resolution so that "Rom 8:28",
"Romans 8:28", "romans chapter 8" and "1 Cor 13:1-13" all normalize to the
same canonical book name.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import List, Optional

try:
    import pythonbible as pb
except Exception:  # pragma: no cover - library must be present in prod
    pb = None  # type: ignore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BibleReference:
    book: str
    chapter: int
    verse_start: Optional[int]
    verse_end: Optional[int]
    reference_text: str
    confidence: float


def extract(text: str) -> List[BibleReference]:
    """Return deduplicated Bible references found in ``text``.

    Falls back to a pattern-only extractor if ``pythonbible`` is unavailable,
    so unit tests can run without the dependency.
    """
    if not text:
        return []

    if pb is not None:
        return _extract_with_pythonbible(text)
    return _extract_with_regex(text)


def _extract_with_pythonbible(text: str) -> List[BibleReference]:
    try:
        found = pb.get_references(text)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("pythonbible failed on text: %s", exc)
        return _extract_with_regex(text)

    results: List[BibleReference] = []
    seen: set[tuple] = set()
    for ref in found:
        book = getattr(ref.book, "title", str(ref.book))
        chapter = int(getattr(ref, "start_chapter", 0) or 0)
        if chapter <= 0:
            continue
        verse_start = getattr(ref, "start_verse", None)
        verse_end = getattr(ref, "end_verse", None)
        verse_start = int(verse_start) if verse_start else None
        verse_end = int(verse_end) if verse_end else None
        if verse_end is not None and verse_start is not None and verse_end == verse_start:
            verse_end = None
        ref_text = _format_reference(book, chapter, verse_start, verse_end)
        key = (book, chapter, verse_start, verse_end)
        if key in seen:
            continue
        seen.add(key)
        results.append(
            BibleReference(
                book=book,
                chapter=chapter,
                verse_start=verse_start,
                verse_end=verse_end,
                reference_text=ref_text,
                confidence=1.0,
            )
        )
    return results


_BOOK_ALIASES = {
    # 66-book canonical list with common abbreviations. Keys are lowercased.
    "genesis": "Genesis", "gen": "Genesis",
    "exodus": "Exodus", "exod": "Exodus", "ex": "Exodus",
    "leviticus": "Leviticus", "lev": "Leviticus",
    "numbers": "Numbers", "num": "Numbers",
    "deuteronomy": "Deuteronomy", "deut": "Deuteronomy",
    "joshua": "Joshua", "josh": "Joshua",
    "judges": "Judges", "judg": "Judges",
    "ruth": "Ruth",
    "1 samuel": "1 Samuel", "1sam": "1 Samuel", "1 sam": "1 Samuel",
    "2 samuel": "2 Samuel", "2sam": "2 Samuel", "2 sam": "2 Samuel",
    "1 kings": "1 Kings", "1kgs": "1 Kings", "1 kgs": "1 Kings",
    "2 kings": "2 Kings", "2kgs": "2 Kings", "2 kgs": "2 Kings",
    "1 chronicles": "1 Chronicles", "1chr": "1 Chronicles", "1 chr": "1 Chronicles",
    "2 chronicles": "2 Chronicles", "2chr": "2 Chronicles", "2 chr": "2 Chronicles",
    "ezra": "Ezra",
    "nehemiah": "Nehemiah", "neh": "Nehemiah",
    "esther": "Esther", "esth": "Esther",
    "job": "Job",
    "psalm": "Psalms", "psalms": "Psalms", "ps": "Psalms",
    "proverbs": "Proverbs", "prov": "Proverbs",
    "ecclesiastes": "Ecclesiastes", "eccl": "Ecclesiastes",
    "song of solomon": "Song of Solomon", "song": "Song of Solomon",
    "isaiah": "Isaiah", "isa": "Isaiah",
    "jeremiah": "Jeremiah", "jer": "Jeremiah",
    "lamentations": "Lamentations", "lam": "Lamentations",
    "ezekiel": "Ezekiel", "ezek": "Ezekiel",
    "daniel": "Daniel", "dan": "Daniel",
    "hosea": "Hosea", "hos": "Hosea",
    "joel": "Joel",
    "amos": "Amos",
    "obadiah": "Obadiah", "obad": "Obadiah",
    "jonah": "Jonah",
    "micah": "Micah", "mic": "Micah",
    "nahum": "Nahum", "nah": "Nahum",
    "habakkuk": "Habakkuk", "hab": "Habakkuk",
    "zephaniah": "Zephaniah", "zeph": "Zephaniah",
    "haggai": "Haggai", "hag": "Haggai",
    "zechariah": "Zechariah", "zech": "Zechariah",
    "malachi": "Malachi", "mal": "Malachi",
    "matthew": "Matthew", "matt": "Matthew", "mt": "Matthew",
    "mark": "Mark", "mk": "Mark",
    "luke": "Luke", "lk": "Luke",
    "john": "John", "jn": "John",
    "acts": "Acts",
    "romans": "Romans", "rom": "Romans",
    "1 corinthians": "1 Corinthians", "1 cor": "1 Corinthians", "1cor": "1 Corinthians",
    "2 corinthians": "2 Corinthians", "2 cor": "2 Corinthians", "2cor": "2 Corinthians",
    "galatians": "Galatians", "gal": "Galatians",
    "ephesians": "Ephesians", "eph": "Ephesians",
    "philippians": "Philippians", "phil": "Philippians",
    "colossians": "Colossians", "col": "Colossians",
    "1 thessalonians": "1 Thessalonians", "1 thess": "1 Thessalonians",
    "2 thessalonians": "2 Thessalonians", "2 thess": "2 Thessalonians",
    "1 timothy": "1 Timothy", "1 tim": "1 Timothy",
    "2 timothy": "2 Timothy", "2 tim": "2 Timothy",
    "titus": "Titus",
    "philemon": "Philemon", "phlm": "Philemon",
    "hebrews": "Hebrews", "heb": "Hebrews",
    "james": "James", "jas": "James",
    "1 peter": "1 Peter", "1 pet": "1 Peter",
    "2 peter": "2 Peter", "2 pet": "2 Peter",
    "1 john": "1 John",
    "2 john": "2 John",
    "3 john": "3 John",
    "jude": "Jude",
    "revelation": "Revelation", "rev": "Revelation",
}

_REF_PATTERN = re.compile(
    r"\b(?P<prefix>[1-3]|I{1,3})?\s*"
    r"(?P<book>[A-Za-z][A-Za-z]+)\.?\s+"
    r"(?P<chapter>\d{1,3})"
    r"(?:\s*:\s*(?P<verse_start>\d{1,3})(?:\s*-\s*(?P<verse_end>\d{1,3}))?)?",
)

_ROMAN_MAP = {"I": "1", "II": "2", "III": "3"}


def _extract_with_regex(text: str) -> List[BibleReference]:
    results: List[BibleReference] = []
    seen: set[tuple] = set()
    for match in _REF_PATTERN.finditer(text):
        prefix = match.group("prefix")
        book_raw = match.group("book").lower()
        if prefix:
            prefix_norm = _ROMAN_MAP.get(prefix.upper(), prefix)
            key = f"{prefix_norm} {book_raw}".lower()
        else:
            key = book_raw
        book = _BOOK_ALIASES.get(key)
        if not book and prefix is None:
            # Try two-word books ("song of solomon" etc.).
            continue
        if not book:
            continue
        chapter = int(match.group("chapter"))
        verse_start = int(match.group("verse_start")) if match.group("verse_start") else None
        verse_end = int(match.group("verse_end")) if match.group("verse_end") else None
        ref_text = _format_reference(book, chapter, verse_start, verse_end)
        dedup = (book, chapter, verse_start, verse_end)
        if dedup in seen:
            continue
        seen.add(dedup)
        results.append(
            BibleReference(
                book=book,
                chapter=chapter,
                verse_start=verse_start,
                verse_end=verse_end,
                reference_text=ref_text,
                confidence=0.7,
            )
        )
    return results


def _format_reference(
    book: str, chapter: int, verse_start: Optional[int], verse_end: Optional[int]
) -> str:
    if verse_start is None:
        return f"{book} {chapter}"
    if verse_end is None:
        return f"{book} {chapter}:{verse_start}"
    return f"{book} {chapter}:{verse_start}-{verse_end}"
