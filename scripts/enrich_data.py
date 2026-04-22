"""Backfill enrichment tables into church_data.db.

Writes to NEW tables (avoids ALTER TABLE lock contention with Power BI ODBC
readers). Power BI partitions join these to the base tables at refresh time.

  - sermons_enrichment (sermon_id PK, service_time_band, length_band,
    preacher_gender, language, language_confidence)
  - churches_enrichment (church_id PK, size_tier, primary_language,
    is_bilingual)
  - dim_date_enriched (date PK, year, quarter, month, day, day_of_week,
    is_weekend, is_sunday, iso_week, year_month, year_quarter,
    liturgical_season, is_public_holiday, holiday_name)

Safe to re-run: each enrichment table is fully rebuilt each run.
"""

from __future__ import annotations

import re
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

from dateutil.easter import easter
from gender_guesser.detector import Detector
from langdetect import DetectorFactory, detect_langs
from langdetect.lang_detect_exception import LangDetectException

DetectorFactory.seed = 0  # deterministic
ROOT = Path(__file__).parent.parent
DB_PATH = ROOT / "data" / "church_data.db"
ENRICH_DB_PATH = ROOT / "data" / "church_data_enriched.db"
BIBLE_BOOKS_YAML = ROOT / "data" / "seeds" / "bible_books.yml"


def ensure_column(cur: sqlite3.Cursor, table: str, column: str, decl: str) -> None:
    cur.execute(f"PRAGMA table_info({table})")
    if column not in {row[1] for row in cur.fetchall()}:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


# ---- Service time band ----------------------------------------------------

_PM_PATTERNS = (
    re.compile(r"\b(?:[6-9]|1[0-2])\s*pm\b", re.I),
    re.compile(r"\bpm service\b", re.I),
    re.compile(r"\bevening(?: service)?\b", re.I),
    re.compile(r"\bnight service\b", re.I),
)
_AM_PATTERNS = (
    re.compile(r"\b(?:[6-9]|1[0-2])\s*am\b", re.I),
    re.compile(r"\bam service\b", re.I),
    re.compile(r"\bmorning(?: service)?\b", re.I),
    re.compile(r"\b(?:8|9|10|11)\s*o[' ]?clock\b", re.I),
)


def classify_service_time(title: str | None) -> str:
    if not title:
        return "Unknown"
    for p in _PM_PATTERNS:
        if p.search(title):
            # Differentiate deep-evening from PM
            if re.search(r"\bevening|night\b", title, re.I):
                return "Evening"
            return "PM"
    for p in _AM_PATTERNS:
        if p.search(title):
            return "AM"
    return "Unknown"


# ---- Length band ----------------------------------------------------------


def classify_length(duration_seconds: int | None) -> str:
    if duration_seconds is None or duration_seconds <= 0:
        return "Unknown"
    mins = duration_seconds / 60
    if mins < 20:
        return "Short"
    if mins < 40:
        return "Standard"
    if mins < 60:
        return "Long"
    return "Extended"


# ---- Preacher gender ------------------------------------------------------

_gender_detector = Detector(case_sensitive=False)
_MULTI_SEP_RE = re.compile(r"\s*(?:,|;|&|\band\b|\bwith\b|/|\|)\s*", re.I)


def classify_preacher_gender(preacher: str | None) -> str:
    if not preacher:
        return "Unknown"
    s = preacher.strip().strip("-").strip()
    if not s:
        return "Unknown"
    # Multi-preacher rows
    parts = [p.strip() for p in _MULTI_SEP_RE.split(s) if p.strip()]
    if len(parts) > 1:
        return "Group"
    # Strip "Ps", "Rev", "Dr", "Pastor", "Bishop" prefixes
    tokens = s.split()
    while tokens and tokens[0].lower().rstrip(".") in {
        "ps",
        "pst",
        "pastor",
        "rev",
        "reverend",
        "dr",
        "bishop",
        "father",
        "fr",
        "bro",
        "brother",
        "sister",
        "sr",
        "the",
    }:
        tokens.pop(0)
    if not tokens:
        return "Unknown"
    first = tokens[0].strip(".,")
    if len(first) < 2:
        return "Unknown"
    result = _gender_detector.get_gender(first)
    if result in ("male", "mostly_male"):
        return "M"
    if result in ("female", "mostly_female"):
        return "F"
    return "Unknown"


# ---- Language -------------------------------------------------------------


def classify_language(title: str | None, summary: str | None) -> tuple[str, float | None]:
    """Return (lang_code, confidence). Confidence is None when undetermined."""
    text = " ".join(filter(None, (title or "", summary or "")))
    text = text.strip()
    if len(text) < 15:
        return "und", None
    try:
        langs = detect_langs(text)
    except LangDetectException:
        return "und", None
    if not langs:
        return "und", None
    top = langs[0]
    if top.prob < 0.75:
        return "und", round(top.prob, 3)
    return top.lang, round(top.prob, 3)


# ---- Size tier for churches ----------------------------------------------


def classify_size_tier(sermon_count_12mo: int) -> str:
    # Based on rolling 12-month sermon count.
    if sermon_count_12mo == 0:
        return "Dormant"
    if sermon_count_12mo < 12:
        return "Tiny"
    if sermon_count_12mo < 52:
        return "Small"
    if sermon_count_12mo < 120:
        return "Mid"
    if sermon_count_12mo < 260:
        return "Large"
    return "Mega"


# ---- Liturgical calendar --------------------------------------------------


def liturgical_season(d: date) -> str:
    y = d.year
    easter_sunday = easter(y)
    ash_wednesday = easter_sunday - timedelta(days=46)
    pentecost = easter_sunday + timedelta(days=49)
    christmas = date(y, 12, 25)
    # Advent: 4 Sundays before Christmas inclusive
    advent_start = christmas - timedelta(days=christmas.weekday() + 1 + 21)
    # Christmas season: 25 Dec through 5 Jan
    if d >= date(y, 12, 25) or d <= date(y, 1, 5):
        return "Christmas"
    if advent_start <= d <= date(y, 12, 24):
        return "Advent"
    if ash_wednesday <= d < easter_sunday:
        return "Lent"
    if easter_sunday <= d < pentecost:
        return "Easter"
    if d == pentecost:
        return "Pentecost"
    return "Ordinary"


# ---- AU public holidays (national) ---------------------------------------


def au_public_holidays(y: int) -> dict[date, str]:
    easter_sunday = easter(y)
    h = {
        date(y, 1, 1): "New Year's Day",
        date(y, 1, 26): "Australia Day",
        easter_sunday - timedelta(days=2): "Good Friday",
        easter_sunday - timedelta(days=1): "Easter Saturday",
        easter_sunday: "Easter Sunday",
        easter_sunday + timedelta(days=1): "Easter Monday",
        date(y, 4, 25): "Anzac Day",
        date(y, 12, 25): "Christmas Day",
        date(y, 12, 26): "Boxing Day",
    }
    # Queen's/King's Birthday: second Monday of June (most AU states)
    jun = date(y, 6, 1)
    first_monday = jun + timedelta(days=(7 - jun.weekday()) % 7)
    h[first_monday + timedelta(days=7)] = "Queen's/King's Birthday"
    return h


# ---- Main -----------------------------------------------------------------


def enrich_sermons(src: sqlite3.Connection, out: sqlite3.Connection) -> None:
    cur = out.cursor()
    cur.execute("DROP TABLE IF EXISTS sermons_enrichment")
    cur.execute(
        """
        CREATE TABLE sermons_enrichment (
            sermon_id INTEGER PRIMARY KEY,
            service_time_band TEXT,
            length_band TEXT,
            preacher_gender TEXT,
            language TEXT,
            language_confidence REAL
        )
        """
    )
    rows = src.execute(
        "SELECT id, title, summary, duration_seconds, preacher FROM sermons"
    ).fetchall()
    print(f"  enriching {len(rows)} sermons...")
    batch = []
    for sid, title, summary, dur, preacher in rows:
        lang, conf = classify_language(title, summary)
        batch.append(
            (
                sid,
                classify_service_time(title),
                classify_length(dur),
                classify_preacher_gender(preacher),
                lang,
                conf,
            )
        )
    cur.executemany(
        "INSERT INTO sermons_enrichment VALUES (?, ?, ?, ?, ?, ?)",
        batch,
    )
    out.commit()


def enrich_churches(src: sqlite3.Connection, out: sqlite3.Connection) -> None:
    cur = out.cursor()
    cur.execute("DROP TABLE IF EXISTS churches_enrichment")
    cur.execute(
        """
        CREATE TABLE churches_enrichment (
            church_id INTEGER PRIMARY KEY,
            size_tier TEXT,
            primary_language TEXT,
            is_bilingual INTEGER
        )
        """
    )

    # Rolling 12-month window ending at max sermon_date (data-relative)
    max_sd = src.execute(
        "SELECT MAX(date(sermon_date)) FROM sermons WHERE sermon_date IS NOT NULL"
    ).fetchone()[0]
    if not max_sd:
        print("  no sermon_date values; skipping size_tier")
        return
    cutoff = (
        date.fromisoformat(max_sd) - timedelta(days=365)
    ).isoformat()
    counts = {
        row[0]: row[1]
        for row in src.execute(
            """
            SELECT church_id, COUNT(*)
            FROM sermons
            WHERE sermon_date IS NOT NULL AND date(sermon_date) >= ?
            GROUP BY church_id
            """,
            (cutoff,),
        )
    }

    # Per-church language mix (all-time; determined languages only).
    # sermons_enrichment lives in the enrichment DB; we join by first building
    # a map from sermon_id -> language.
    lang_by_sermon = {
        sid: lang
        for sid, lang in out.execute(
            "SELECT sermon_id, language FROM sermons_enrichment WHERE language IS NOT NULL AND language <> 'und'"
        )
    }
    lang_totals: dict[int, dict[str, int]] = {}
    for church_id, sid in src.execute("SELECT church_id, id FROM sermons"):
        lang = lang_by_sermon.get(sid)
        if lang:
            lang_totals.setdefault(church_id, {}).setdefault(lang, 0)
            lang_totals[church_id][lang] += 1

    def summarise_lang(mix: dict[str, int]) -> tuple[str | None, int]:
        if not mix:
            return None, 0
        total = sum(mix.values())
        ranked = sorted(mix.items(), key=lambda kv: kv[1], reverse=True)
        primary = ranked[0][0]
        bilingual = (
            1 if sum(1 for _, n in ranked if n / total >= 0.10) >= 2 else 0
        )
        return primary, bilingual

    all_ids = [r[0] for r in src.execute("SELECT id FROM churches")]
    rows = []
    for cid in all_ids:
        size_tier = classify_size_tier(counts.get(cid, 0))
        primary, bilingual = summarise_lang(lang_totals.get(cid, {}))
        rows.append((cid, size_tier, primary, bilingual))
    cur.executemany(
        "INSERT INTO churches_enrichment VALUES (?, ?, ?, ?)",
        rows,
    )
    out.commit()
    print(f"  enriched {len(rows)} churches (size/language mix, cutoff {cutoff})")


def build_dim_bible_book(conn: sqlite3.Connection) -> None:
    """Load Bible book metadata seed YAML into dim_bible_book."""
    import yaml

    if not BIBLE_BOOKS_YAML.exists():
        print(f"  seed not found: {BIBLE_BOOKS_YAML}; skipping")
        return
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS dim_bible_book")
    cur.execute(
        """
        CREATE TABLE dim_bible_book (
            book TEXT PRIMARY KEY,
            abbreviation TEXT,
            testament TEXT,
            canonical_order INTEGER,
            genre TEXT,
            chapter_count INTEGER,
            language_of_origin TEXT,
            traditional_author TEXT,
            alias_of TEXT
        )
        """
    )
    with BIBLE_BOOKS_YAML.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or []
    rows = []
    for r in data:
        rows.append(
            (
                r.get("book"),
                r.get("abbreviation"),
                r.get("testament"),
                r.get("canonical_order"),
                r.get("genre"),
                r.get("chapter_count"),
                r.get("language_of_origin"),
                r.get("traditional_author"),
                r.get("alias_of"),
            )
        )
    cur.executemany(
        "INSERT INTO dim_bible_book VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    print(f"  dim_bible_book populated: {len(rows)} rows")


def build_dim_date_enriched(conn: sqlite3.Connection) -> None:
    """Write the dim_date_enriched table to the given connection (enrichment DB)."""
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS dim_date_enriched")
    cur.execute(
        """
        CREATE TABLE dim_date_enriched (
            date TEXT PRIMARY KEY,
            year INTEGER NOT NULL,
            quarter INTEGER NOT NULL,
            month INTEGER NOT NULL,
            day INTEGER NOT NULL,
            day_of_week INTEGER NOT NULL,   -- 1=Mon..7=Sun
            is_weekend INTEGER NOT NULL,
            is_sunday INTEGER NOT NULL,
            iso_week INTEGER NOT NULL,
            year_month TEXT NOT NULL,
            year_quarter TEXT NOT NULL,
            liturgical_season TEXT NOT NULL,
            is_public_holiday INTEGER NOT NULL,
            holiday_name TEXT
        )
        """
    )
    rows = []
    start = date(2000, 1, 1)
    end = date(2035, 12, 31)
    holidays_by_year: dict[int, dict[date, str]] = {}
    d = start
    while d <= end:
        if d.year not in holidays_by_year:
            holidays_by_year[d.year] = au_public_holidays(d.year)
        hname = holidays_by_year[d.year].get(d)
        rows.append(
            (
                d.isoformat(),
                d.year,
                (d.month - 1) // 3 + 1,
                d.month,
                d.day,
                d.isoweekday(),
                1 if d.isoweekday() >= 6 else 0,
                1 if d.isoweekday() == 7 else 0,
                d.isocalendar().week,
                f"{d.year:04d}-{d.month:02d}",
                f"{d.year} Q{(d.month - 1) // 3 + 1}",
                liturgical_season(d),
                1 if hname else 0,
                hname,
            )
        )
        d += timedelta(days=1)
    cur.executemany(
        """
        INSERT INTO dim_date_enriched VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    print(f"  dim_date_enriched populated: {len(rows)} rows")


def main() -> int:
    if not DB_PATH.exists():
        print(f"database not found: {DB_PATH}", file=sys.stderr)
        return 1
    # Source DB opened read-only (URI mode) so we don't fight Power BI for locks.
    src_uri = f"file:{DB_PATH}?mode=ro"
    with sqlite3.connect(src_uri, uri=True, timeout=60) as src, \
         sqlite3.connect(ENRICH_DB_PATH, timeout=60) as out:
        src.execute("PRAGMA busy_timeout = 60000")
        out.execute("PRAGMA busy_timeout = 60000")
        print("enrich_data: sermons_enrichment")
        enrich_sermons(src, out)
        print("enrich_data: churches_enrichment")
        enrich_churches(src, out)
        print("enrich_data: dim_date_enriched")
        build_dim_date_enriched(out)
        print("enrich_data: dim_bible_book")
        build_dim_bible_book(out)
    print(f"done. enrichment db: {ENRICH_DB_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
