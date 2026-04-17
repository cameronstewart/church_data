"""SQLite schema and connection helpers."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import config

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS churches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    denomination TEXT,
    website TEXT,
    rss_feed_url TEXT UNIQUE,
    city TEXT,
    state TEXT,
    country TEXT DEFAULT 'Australia',
    lat REAL,
    lon REAL,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sermons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    church_id INTEGER NOT NULL REFERENCES churches(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    author TEXT,
    summary TEXT,
    sermon_date TEXT,
    published_at TEXT,
    audio_url TEXT,
    duration_seconds INTEGER,
    guid TEXT NOT NULL UNIQUE,
    source_link TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_sermons_date ON sermons(sermon_date);
CREATE INDEX IF NOT EXISTS idx_sermons_church ON sermons(church_id);

CREATE TABLE IF NOT EXISTS bible_references (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sermon_id INTEGER NOT NULL REFERENCES sermons(id) ON DELETE CASCADE,
    book TEXT NOT NULL,
    chapter INTEGER NOT NULL,
    verse_start INTEGER,
    verse_end INTEGER,
    reference_text TEXT,
    confidence REAL DEFAULT 1.0
);

CREATE INDEX IF NOT EXISTS idx_bible_book_chapter ON bible_references(book, chapter);
CREATE INDEX IF NOT EXISTS idx_bible_sermon ON bible_references(sermon_id);

CREATE TABLE IF NOT EXISTS themes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sermon_id INTEGER NOT NULL REFERENCES sermons(id) ON DELETE CASCADE,
    theme TEXT NOT NULL,
    confidence REAL DEFAULT 1.0
);

CREATE INDEX IF NOT EXISTS idx_themes_theme ON themes(theme);
CREATE INDEX IF NOT EXISTS idx_themes_sermon ON themes(sermon_id);

CREATE TABLE IF NOT EXISTS feed_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    notes TEXT,
    found_at TEXT DEFAULT (datetime('now')),
    checked_at TEXT
);

CREATE TABLE IF NOT EXISTS ingestion_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    feeds_processed INTEGER DEFAULT 0,
    sermons_added INTEGER DEFAULT 0,
    errors INTEGER DEFAULT 0,
    notes TEXT
);
"""


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Path | None = None) -> Path:
    path = db_path or config.DB_PATH
    config.ensure_data_dirs()
    with connect(path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    return path


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def upsert_church(conn: sqlite3.Connection, church: dict) -> int:
    """Insert or update a church by rss_feed_url (if present) or name."""
    cur = conn.cursor()
    existing = None
    if church.get("rss_feed_url"):
        existing = cur.execute(
            "SELECT id FROM churches WHERE rss_feed_url = ?",
            (church["rss_feed_url"],),
        ).fetchone()
    if not existing:
        existing = cur.execute(
            "SELECT id FROM churches WHERE name = ? AND IFNULL(city,'') = IFNULL(?, '')",
            (church["name"], church.get("city")),
        ).fetchone()

    fields = (
        "name",
        "denomination",
        "website",
        "rss_feed_url",
        "city",
        "state",
        "country",
        "lat",
        "lon",
    )
    values = tuple(church.get(f) for f in fields)

    if existing:
        cur.execute(
            f"""UPDATE churches SET
                   name = COALESCE(?, name),
                   denomination = COALESCE(?, denomination),
                   website = COALESCE(?, website),
                   rss_feed_url = COALESCE(?, rss_feed_url),
                   city = COALESCE(?, city),
                   state = COALESCE(?, state),
                   country = COALESCE(?, country),
                   lat = COALESCE(?, lat),
                   lon = COALESCE(?, lon),
                   updated_at = datetime('now')
               WHERE id = ?""",
            values + (existing["id"],),
        )
        return int(existing["id"])
    cur.execute(
        f"INSERT INTO churches ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
        values,
    )
    return int(cur.lastrowid)


def insert_sermon(conn: sqlite3.Connection, sermon: dict) -> int | None:
    """Insert a sermon; return its id, or None if it was a duplicate GUID."""
    cur = conn.cursor()
    cur.execute(
        """INSERT OR IGNORE INTO sermons
              (church_id, title, author, summary, sermon_date, published_at,
               audio_url, duration_seconds, guid, source_link)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            sermon["church_id"],
            sermon["title"],
            sermon.get("author"),
            sermon.get("summary"),
            sermon.get("sermon_date"),
            sermon.get("published_at"),
            sermon.get("audio_url"),
            sermon.get("duration_seconds"),
            sermon["guid"],
            sermon.get("source_link"),
        ),
    )
    if cur.rowcount == 0:
        return None
    return int(cur.lastrowid)


def insert_bible_refs(conn: sqlite3.Connection, sermon_id: int, refs: list[dict]) -> None:
    if not refs:
        return
    conn.executemany(
        """INSERT INTO bible_references
              (sermon_id, book, chapter, verse_start, verse_end, reference_text, confidence)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                sermon_id,
                r["book"],
                r["chapter"],
                r.get("verse_start"),
                r.get("verse_end"),
                r.get("reference_text"),
                r.get("confidence", 1.0),
            )
            for r in refs
        ],
    )


def insert_themes(conn: sqlite3.Connection, sermon_id: int, themes: list[dict]) -> None:
    if not themes:
        return
    conn.executemany(
        "INSERT INTO themes (sermon_id, theme, confidence) VALUES (?, ?, ?)",
        [(sermon_id, t["theme"], t.get("confidence", 1.0)) for t in themes],
    )


def record_feed_candidate(
    conn: sqlite3.Connection, url: str, source: str, notes: str | None = None
) -> None:
    conn.execute(
        """INSERT INTO feed_candidates (url, source, notes)
           VALUES (?, ?, ?)
           ON CONFLICT(url) DO UPDATE SET
               source = excluded.source,
               notes = excluded.notes""",
        (url, source, notes),
    )


def start_run(conn: sqlite3.Connection, command: str) -> int:
    cur = conn.execute(
        "INSERT INTO ingestion_runs (command, started_at) VALUES (?, datetime('now'))",
        (command,),
    )
    return int(cur.lastrowid)


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    feeds_processed: int,
    sermons_added: int,
    errors: int,
    notes: str | None = None,
) -> None:
    conn.execute(
        """UPDATE ingestion_runs
              SET finished_at = datetime('now'),
                  feeds_processed = ?,
                  sermons_added = ?,
                  errors = ?,
                  notes = ?
            WHERE id = ?""",
        (feeds_processed, sermons_added, errors, notes, run_id),
    )
