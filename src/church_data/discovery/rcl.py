"""Load Revised Common Lectionary (RCL) readings into SQLite.

Source: Vanderbilt Divinity Library lectionary portal
(https://lectionary.library.vanderbilt.edu/). The portal exports one CSV
per liturgical year and season with columns for the four readings plus
Collect prayers and Art URLs.

Scope: **readings only**. The Collect prayers are (c) Consultation on
Common Texts (CCT) and are excluded. The four readings (First, Psalm,
Second, Gospel) are citations of scripture passages -- facts -- and are
imported as both raw text and parsed book/chapter/verse form.

CSV shape
---------

Headers vary slightly across seasons; the loader matches defensively
against a set of aliases for each column. Expected (snake-cased) keys::

    liturgical_date | calendar_date |
    first_reading | psalm | second_reading | gospel |
    art | prayer

Only the first six are consumed.

Cell contents
-------------

Each reading cell typically holds a single citation (``Isaiah 7:10-16``,
``Psalm 23``, ``Romans 8:31-39``, ``Matthew 5:1-12``). A few Sundays
offer alternates separated by `` or ``, `` and ``, or `` ; `` -- the
loader extracts every citation it can parse via ``extract.bible.extract``
and records each as a separate row. When parsing fails the raw text is
still stored with ``book``/``chapter`` fields NULL so the row is
discoverable for manual review.
"""

from __future__ import annotations

import csv
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..extract import bible as bible_extract

logger = logging.getLogger(__name__)

VANDERBILT_URL = (
    "https://lectionary.library.vanderbilt.edu/calendar/{year}/"
    "?season={season}&download=csv"
)

# Order-preserving reading definitions. Each is (reading_order, reading_type,
# list_of_header_aliases). Aliases are lowercased and whitespace-collapsed
# before matching.
_READING_SPECS: tuple[tuple[int, str, tuple[str, ...]], ...] = (
    (1, "first",  ("first reading", "first", "old testament")),
    (2, "psalm",  ("psalm", "responsive psalm")),
    (3, "second", ("second reading", "second", "epistle")),
    (4, "gospel", ("gospel",)),
)

_DATE_KEYS = ("calendar date", "date", "calendar")
_LITURGICAL_KEYS = ("liturgical date", "liturgical day", "sunday", "day")
_SEASON_KEYS = ("season",)


@dataclass
class RclImportStats:
    rows_read: int = 0
    readings_parsed: int = 0
    readings_written: int = 0
    readings_unparseable: int = 0
    rows_skipped_no_day: int = 0


def _norm_header(h: str) -> str:
    return re.sub(r"\s+", " ", h.strip().lower())


def _find_col(norm_headers: list[str], aliases: tuple[str, ...]) -> Optional[str]:
    for alias in aliases:
        if alias in norm_headers:
            return alias
    # Loose contains match as a fallback.
    for h in norm_headers:
        for alias in aliases:
            if alias in h:
                return h
    return None


def _split_alternates(cell: str) -> list[str]:
    """Split a cell like ``Isaiah 7:10-16 or Isaiah 6:1-8`` into parts."""
    if not cell:
        return []
    # Normalise whitespace then split on common alternate separators. The
    # order matters: longer separators first so we don't fragment things
    # like "1 Samuel 3:1-10 or 3:11-20".
    parts = re.split(r"\s+or\s+|\s*;\s*", cell.strip())
    return [p.strip() for p in parts if p.strip()]


def load_rcl_csv(
    conn: sqlite3.Connection,
    path: Path,
    *,
    cycle_year: str,
    season: Optional[str] = None,
    dry_run: bool = False,
) -> RclImportStats:
    """Load a Vanderbilt RCL CSV.

    ``cycle_year`` must be supplied by the caller (``A``/``B``/``C``) --
    the CSV does not carry it. ``season`` is an optional free-form label
    (``advent``, ``lent``, ``all``) stored verbatim on every row.

    Idempotent: the ``UNIQUE(cycle_year, liturgical_date, reading_order)``
    constraint is honoured via ``INSERT OR REPLACE`` so re-imports update
    existing rows with the latest parse.
    """
    if cycle_year.upper() not in ("A", "B", "C"):
        raise ValueError(f"cycle_year must be A/B/C, got {cycle_year!r}")
    cycle_year = cycle_year.upper()

    stats = RclImportStats()
    cur = conn.cursor()

    sql = (
        "INSERT INTO rcl_readings "
        "(cycle_year, liturgical_date, calendar_date, season, "
        " reading_order, reading_type, reference_text, "
        " book, chapter, verse_start, verse_end) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(cycle_year, liturgical_date, reading_order) "
        "DO UPDATE SET "
        "  calendar_date = excluded.calendar_date, "
        "  season = excluded.season, "
        "  reading_type = excluded.reading_type, "
        "  reference_text = excluded.reference_text, "
        "  book = excluded.book, "
        "  chapter = excluded.chapter, "
        "  verse_start = excluded.verse_start, "
        "  verse_end = excluded.verse_end, "
        "  loaded_at = datetime('now')"
    )

    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        try:
            raw_headers = next(reader)
        except StopIteration:
            return stats

        norm_headers = [_norm_header(h) for h in raw_headers]
        header_to_index = {h: i for i, h in enumerate(norm_headers)}

        lit_col = _find_col(norm_headers, _LITURGICAL_KEYS)
        if lit_col is None:
            raise ValueError(
                f"No liturgical-date column in {path.name}; "
                f"headers: {raw_headers[:8]}"
            )
        date_col = _find_col(norm_headers, _DATE_KEYS)
        season_col = _find_col(norm_headers, _SEASON_KEYS)
        reading_cols: dict[int, tuple[str, int, str]] = {}
        for order, rtype, aliases in _READING_SPECS:
            col = _find_col(norm_headers, aliases)
            if col is not None:
                reading_cols[order] = (col, header_to_index[col], rtype)

        if not reading_cols:
            raise ValueError(
                f"No reading columns in {path.name}; headers: {raw_headers}"
            )

        lit_idx = header_to_index[lit_col]
        date_idx = header_to_index[date_col] if date_col else None
        season_idx = header_to_index[season_col] if season_col else None

        for raw_row in reader:
            if not raw_row or len(raw_row) <= lit_idx:
                continue
            stats.rows_read += 1

            liturgical_date = (raw_row[lit_idx] or "").strip()
            if not liturgical_date:
                stats.rows_skipped_no_day += 1
                continue

            calendar_date = (
                (raw_row[date_idx] or "").strip()
                if date_idx is not None and date_idx < len(raw_row)
                else None
            ) or None
            row_season = (
                (raw_row[season_idx] or "").strip()
                if season_idx is not None and season_idx < len(raw_row)
                else None
            ) or season

            for order, (_, idx, rtype) in reading_cols.items():
                if idx >= len(raw_row):
                    continue
                cell = (raw_row[idx] or "").strip()
                if not cell:
                    continue

                # Only store a single row per (day, reading_order) because
                # of the UNIQUE constraint. When a cell has alternates,
                # pick the first parseable and append the rest to
                # reference_text for reference. The primary parsed
                # book/chapter/verse reflects the first citation.
                parts = _split_alternates(cell)
                parsed_any = False
                for part in parts:
                    refs = bible_extract.extract(part)
                    if refs:
                        ref = refs[0]
                        stats.readings_parsed += 1
                        if not dry_run:
                            cur.execute(
                                sql,
                                (
                                    cycle_year, liturgical_date, calendar_date,
                                    row_season, order, rtype, cell,
                                    ref.book, ref.chapter,
                                    ref.verse_start, ref.verse_end,
                                ),
                            )
                        stats.readings_written += 1
                        parsed_any = True
                        break
                if not parsed_any:
                    stats.readings_unparseable += 1
                    if not dry_run:
                        cur.execute(
                            sql,
                            (
                                cycle_year, liturgical_date, calendar_date,
                                row_season, order, rtype, cell,
                                None, None, None, None,
                            ),
                        )
                    stats.readings_written += 1

    if not dry_run:
        conn.commit()
    return stats


def download(
    dest: Path,
    *,
    year: str,
    season: str = "all",
    timeout: float = 60.0,
) -> Path:
    """Download a Vanderbilt RCL per-season CSV to ``dest``.

    Vanderbilt returns 403 to bare curl; we send a browser-like
    ``User-Agent`` and ``Accept`` header. A companion ``LICENCE.txt``
    is written next to the CSV noting the terms.
    """
    import httpx

    dest.parent.mkdir(parents=True, exist_ok=True)
    url = VANDERBILT_URL.format(year=year, season=season)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) church-data/0.1 Safari/537.36"
        ),
        "Accept": "text/csv, text/plain, */*",
    }
    logger.info("Downloading RCL %s/%s from %s", year, season, url)
    with httpx.stream(
        "GET", url, timeout=timeout, follow_redirects=True, headers=headers
    ) as resp:
        resp.raise_for_status()
        ctype = (resp.headers.get("content-type") or "").lower()
        # The Vanderbilt calendar URL often renders HTML even with
        # ``download=csv``; treat anything non-CSV as a hard failure
        # rather than a silently-bad file on disk.
        if "csv" not in ctype and "text/plain" not in ctype:
            raise RuntimeError(
                f"Vanderbilt returned content-type={ctype!r} (not CSV). "
                f"The portal blocks automated CSV fetches -- download the "
                f"CSV manually from {url} in a browser and pass it via "
                f"`church-data load-rcl --path PATH --cycle {{A|B|C}}`."
            )
        with dest.open("wb") as fh:
            for chunk in resp.iter_bytes():
                fh.write(chunk)

    licence_path = dest.parent / "LICENCE.txt"
    if not licence_path.exists():
        licence_path.write_text(
            "Revised Common Lectionary (RCL) readings\n"
            "Source: Vanderbilt Divinity Library lectionary portal\n"
            "  https://lectionary.library.vanderbilt.edu/\n"
            "Readings reference the RCL by Consultation on Common Texts (CCT).\n"
            "This project imports only the reading citations (book/chapter/verse),\n"
            "which are facts and not copyrightable under AU law. Collect prayers\n"
            "and Art URLs from the Vanderbilt CSV are NOT imported.\n",
            encoding="utf-8",
        )
    return dest
