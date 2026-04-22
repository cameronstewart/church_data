"""Load OpenBible.info verse-to-verse cross-references into SQLite.

Source: https://www.openbible.info/labs/cross-references/ (CC-BY 4.0).
Default download mirror is the scrollmapper/bible_databases 2025 branch
tab-delimited file, which skips the zip-unpack step.

File format
-----------

Tab-delimited, three columns::

    From Verse\tTo Verse\tVotes
    Gen.1.1\tJohn.1.1\t23
    Gen.1.1\tHeb.11.3\t19
    Prov.8.22\tProv.8.22-Prov.8.30\t4

Refs use OSIS-ish book codes (``Gen``, ``1Cor``, ``Ps``, ``Matt``) joined
by dots: ``Book.Chapter.Verse``. Targets may be single verses or
hyphenated ranges of form ``Book.Chapter.Verse-Book.Chapter.Verse``
(same book/chapter on both sides for in-chapter ranges). The first line
starts with a ``#`` comment containing licence attribution.

Canonicalisation maps OSIS codes to the 66-book titles used by the rest
of the project via ``extract.bible.osis_to_book``. Unrecognised codes
(deuterocanon, typos) are skipped with a ``rows_skipped_unknown_book``
count so the loader is tolerant of the occasional upstream drift.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

from ..extract.bible import osis_to_book

logger = logging.getLogger(__name__)

SCROLLMAPPER_URL = (
    "https://raw.githubusercontent.com/scrollmapper/bible_databases/"
    "2025/sources/extras/cross_references.txt"
)


@dataclass
class CrossRefStats:
    rows_read: int = 0
    rows_written: int = 0
    rows_skipped_comment: int = 0
    rows_skipped_unknown_book: int = 0
    rows_skipped_malformed: int = 0


def _parse_ref(raw: str) -> Optional[tuple[str, int, int]]:
    """Parse ``Gen.1.1`` -> ("Genesis", 1, 1). Returns None on failure."""
    parts = raw.strip().split(".")
    if len(parts) != 3:
        return None
    book = osis_to_book(parts[0])
    if book is None:
        return None
    try:
        chapter = int(parts[1])
        verse = int(parts[2])
    except ValueError:
        return None
    return book, chapter, verse


def _parse_target(raw: str) -> Optional[tuple[str, int, int, int]]:
    """Parse the target column: single verse or hyphenated range.

    Returns ``(book, chapter, verse_start, verse_end)`` or ``None``.
    For single-verse targets ``verse_end == verse_start``.
    """
    raw = raw.strip()
    if "-" in raw:
        left, right = raw.split("-", 1)
        start = _parse_ref(left)
        end = _parse_ref(right)
        if not start or not end:
            return None
        book_s, chap_s, v_start = start
        book_e, chap_e, v_end = end
        # Ranges that cross books or chapters are rare; for this dataset
        # we only keep in-chapter ranges so the (book, chapter) key stays
        # coherent. Cross-chapter ranges fall back to a single-verse pin
        # at the start so they are still queryable.
        if book_s != book_e or chap_s != chap_e:
            return book_s, chap_s, v_start, v_start
        return book_s, chap_s, v_start, v_end
    single = _parse_ref(raw)
    if single is None:
        return None
    book, chapter, verse = single
    return book, chapter, verse, verse


def _iter_rows(path: Path) -> Iterator[tuple[str, str, str]]:
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            if line.startswith("#"):
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 2:
                continue
            from_raw = parts[0]
            to_raw = parts[1]
            votes_raw = parts[2] if len(parts) >= 3 else "0"
            yield from_raw, to_raw, votes_raw


def load_cross_refs(
    conn: sqlite3.Connection,
    path: Path,
    *,
    dry_run: bool = False,
    batch_size: int = 5000,
) -> CrossRefStats:
    """Load OpenBible cross-references from a tab-delimited file.

    Idempotent: uses ``INSERT ... ON CONFLICT DO UPDATE`` so re-running
    updates ``votes`` and ``loaded_at`` without duplicating rows.
    """
    stats = CrossRefStats()
    cur = conn.cursor()

    sql = (
        "INSERT INTO bible_cross_refs "
        "(from_book, from_chapter, from_verse, "
        " to_book, to_chapter, to_verse_start, to_verse_end, votes) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(from_book, from_chapter, from_verse, "
        "            to_book, to_chapter, to_verse_start, to_verse_end) "
        "DO UPDATE SET votes = excluded.votes, "
        "              loaded_at = datetime('now')"
    )

    batch: list[tuple] = []
    for from_raw, to_raw, votes_raw in _iter_rows(path):
        stats.rows_read += 1
        src = _parse_ref(from_raw)
        if src is None:
            if "." not in from_raw:
                stats.rows_skipped_malformed += 1
            else:
                stats.rows_skipped_unknown_book += 1
            continue
        tgt = _parse_target(to_raw)
        if tgt is None:
            stats.rows_skipped_unknown_book += 1
            continue
        try:
            votes = int(votes_raw)
        except (TypeError, ValueError):
            votes = 0

        from_book, from_chap, from_verse = src
        to_book, to_chap, to_v_start, to_v_end = tgt
        batch.append(
            (from_book, from_chap, from_verse,
             to_book, to_chap, to_v_start, to_v_end, votes)
        )

        if not dry_run and len(batch) >= batch_size:
            cur.executemany(sql, batch)
            stats.rows_written += len(batch)
            batch.clear()

    if not dry_run and batch:
        cur.executemany(sql, batch)
        stats.rows_written += len(batch)
        batch.clear()

    if dry_run:
        stats.rows_written = stats.rows_read - (
            stats.rows_skipped_comment
            + stats.rows_skipped_unknown_book
            + stats.rows_skipped_malformed
        )
    else:
        conn.commit()

    return stats


def download(dest: Path, *, url: str = SCROLLMAPPER_URL, timeout: float = 60.0) -> Path:
    """Download the cross-references file to ``dest``. Returns the path.

    Uses ``httpx`` since it is already a project dependency. Writes a
    companion ``LICENCE.txt`` next to the file so the CC-BY attribution
    travels with the data.
    """
    import httpx

    dest.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Downloading cross-references from %s", url)
    with httpx.stream("GET", url, timeout=timeout, follow_redirects=True) as resp:
        resp.raise_for_status()
        with dest.open("wb") as fh:
            for chunk in resp.iter_bytes():
                fh.write(chunk)

    licence_path = dest.parent / "LICENCE.txt"
    licence_path.write_text(
        "OpenBible.info cross-references\n"
        "Source: https://www.openbible.info/labs/cross-references/\n"
        "Mirror: https://github.com/scrollmapper/bible_databases (2025)\n"
        "Licence: Creative Commons Attribution 4.0 International (CC-BY 4.0)\n"
        "Attribution: \"Cross-references courtesy of OpenBible.info\"\n",
        encoding="utf-8",
    )
    return dest
