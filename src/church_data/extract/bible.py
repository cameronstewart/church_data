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


# Short ISBE-style abbreviations that pythonbible does not recognise out of
# the box. Expanded to long forms before extraction so citations like
# ``Ex 6:20`` or ``Le 8:1-36`` in ISBE article bodies are caught. Matches
# only when followed by a chapter number to avoid corrupting ordinary
# prose (e.g. the word "Ex" in "Ex-president").
_ISBE_SHORT_ABBREV = {
    "Ge": "Genesis",
    "Ex": "Exodus",
    "Le": "Leviticus",
    "Nu": "Numbers",
    "De": "Deuteronomy",
    "Jos": "Joshua",
    "Jud": "Judges",
    "Ru": "Ruth",
    "1Sa": "1 Samuel", "2Sa": "2 Samuel",
    "1Ki": "1 Kings", "2Ki": "2 Kings",
    "1Ch": "1 Chronicles", "2Ch": "2 Chronicles",
    "Ezr": "Ezra",
    "Ne": "Nehemiah",
    "Es": "Esther",
    "Pr": "Proverbs",
    "Ec": "Ecclesiastes",
    "So": "Song of Solomon",
    "Isa": "Isaiah",
    "Jer": "Jeremiah",
    "La": "Lamentations",
    "Eze": "Ezekiel",
    "Da": "Daniel",
    "Ho": "Hosea",
    "Jl": "Joel",
    "Am": "Amos",
    "Ob": "Obadiah",
    "Jon": "Jonah",
    "Mi": "Micah",
    "Na": "Nahum",
    "Hab": "Habakkuk",
    "Zep": "Zephaniah",
    "Hag": "Haggai",
    "Zec": "Zechariah",
    "Mal": "Malachi",
    "Mt": "Matthew", "Mk": "Mark", "Lu": "Luke", "Joh": "John",
    "Ac": "Acts",
    "Ro": "Romans",
    "1Co": "1 Corinthians", "2Co": "2 Corinthians",
    "Ga": "Galatians", "Eph": "Ephesians",
    "Php": "Philippians", "Col": "Colossians",
    "1Th": "1 Thessalonians", "2Th": "2 Thessalonians",
    "1Ti": "1 Timothy", "2Ti": "2 Timothy",
    "Tit": "Titus", "Phm": "Philemon",
    "Heb": "Hebrews", "Jas": "James",
    "1Pe": "1 Peter", "2Pe": "2 Peter",
    "1Jo": "1 John", "2Jo": "2 John", "3Jo": "3 John",
    "Jude": "Jude", "Re": "Revelation",
}

_ISBE_ABBREV_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(
        _ISBE_SHORT_ABBREV, key=len, reverse=True
    )) + r")\s+(\d)"
)


def _expand_isbe_abbrevs(text: str) -> str:
    """Expand short ISBE abbreviations (Ex 6:20 -> Exodus 6:20)."""
    def _sub(match: re.Match) -> str:
        return f"{_ISBE_SHORT_ABBREV[match.group(1)]} {match.group(2)}"
    return _ISBE_ABBREV_RE.sub(_sub, text)


def _extract_with_pythonbible(text: str) -> List[BibleReference]:
    text = _expand_isbe_abbrevs(text)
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

# OSIS book-code map: canonical three-letter-ish identifiers used by
# OpenBible.info cross-references and other machine-readable exports.
# Maps `Gen`, `1Cor`, `Ps` -> canonical 66-book title used elsewhere in
# this module and in bible_references.book.
OSIS_TO_BOOK: dict[str, str] = {
    "Gen": "Genesis", "Exod": "Exodus", "Lev": "Leviticus",
    "Num": "Numbers", "Deut": "Deuteronomy", "Josh": "Joshua",
    "Judg": "Judges", "Ruth": "Ruth",
    "1Sam": "1 Samuel", "2Sam": "2 Samuel",
    "1Kgs": "1 Kings", "2Kgs": "2 Kings",
    "1Chr": "1 Chronicles", "2Chr": "2 Chronicles",
    "Ezra": "Ezra", "Neh": "Nehemiah", "Esth": "Esther",
    "Job": "Job", "Ps": "Psalms", "Prov": "Proverbs",
    "Eccl": "Ecclesiastes", "Song": "Song of Solomon",
    "Isa": "Isaiah", "Jer": "Jeremiah", "Lam": "Lamentations",
    "Ezek": "Ezekiel", "Dan": "Daniel", "Hos": "Hosea",
    "Joel": "Joel", "Amos": "Amos", "Obad": "Obadiah",
    "Jonah": "Jonah", "Mic": "Micah", "Nah": "Nahum",
    "Hab": "Habakkuk", "Zeph": "Zephaniah", "Hag": "Haggai",
    "Zech": "Zechariah", "Mal": "Malachi",
    "Matt": "Matthew", "Mark": "Mark", "Luke": "Luke", "John": "John",
    "Acts": "Acts", "Rom": "Romans",
    "1Cor": "1 Corinthians", "2Cor": "2 Corinthians",
    "Gal": "Galatians", "Eph": "Ephesians",
    "Phil": "Philippians", "Col": "Colossians",
    "1Thess": "1 Thessalonians", "2Thess": "2 Thessalonians",
    "1Tim": "1 Timothy", "2Tim": "2 Timothy",
    "Titus": "Titus", "Phlm": "Philemon",
    "Heb": "Hebrews", "Jas": "James",
    "1Pet": "1 Peter", "2Pet": "2 Peter",
    "1John": "1 John", "2John": "2 John", "3John": "3 John",
    "Jude": "Jude", "Rev": "Revelation",
}


def osis_to_book(code: str) -> Optional[str]:
    """Map an OSIS book code (e.g. ``Gen``, ``1Cor``, ``Ps``) to a canonical
    66-book name. Case-insensitive on the first letter. Returns ``None``
    if the code is not recognised.
    """
    if not code:
        return None
    # Exact match first (fastest path).
    if code in OSIS_TO_BOOK:
        return OSIS_TO_BOOK[code]
    # Try title-case normalisation ("gen" -> "Gen", "1cor" -> "1Cor").
    s = code.strip()
    if s[:1].isdigit():
        # Numbered books: "1cor" -> "1Cor"
        norm = s[0] + s[1:].capitalize()
    else:
        norm = s.capitalize()
    return OSIS_TO_BOOK.get(norm)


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
