"""Copy enrichment tables from data/church_data_enriched.db into the main
data/church_data.db using SQLite ATTACH. Run while Power BI Desktop is NOT
holding an ODBC lock on the main database.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "church_data.db"
ENRICH_DB_PATH = Path(__file__).parent.parent / "data" / "church_data_enriched.db"
TABLES = ("sermons_enrichment", "dim_date_enriched", "dim_bible_book")  # churches_enrichment handled specially


def main() -> int:
    if not DB_PATH.exists():
        print(f"main db not found: {DB_PATH}", file=sys.stderr)
        return 1
    if not ENRICH_DB_PATH.exists():
        print(f"enrichment db not found: {ENRICH_DB_PATH}", file=sys.stderr)
        return 1

    with sqlite3.connect(DB_PATH, timeout=120) as conn:
        conn.execute("PRAGMA busy_timeout = 120000")
        conn.execute("ATTACH DATABASE ? AS enrich", (str(ENRICH_DB_PATH.resolve()),))
        visible = [r[0] for r in conn.execute("SELECT name FROM enrich.sqlite_master WHERE type='table' ORDER BY name")]
        print(f"  enrich tables visible via ATTACH: {visible}")
        for tbl in TABLES:
            print(f"  copying {tbl}...")
            conn.execute(f"DROP TABLE IF EXISTS main.{tbl}")
            conn.execute(f"CREATE TABLE main.{tbl} AS SELECT * FROM enrich.{tbl}")
            n = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            print(f"    {n} rows")

        # churches_enrichment: LEFT JOIN the ACNC matches in during the copy
        # so Power BI sees a single churches_enrichment with all columns.
        print("  building merged churches_enrichment (+ ACNC)...")
        conn.execute("DROP TABLE IF EXISTS main.churches_enrichment")
        if "acnc_matches" in visible:
            conn.execute(
                """
                CREATE TABLE main.churches_enrichment AS
                SELECT
                    ce.church_id,
                    ce.size_tier,
                    ce.primary_language,
                    ce.is_bilingual,
                    am.abn,
                    am.charity_legal_name,
                    am.acnc_charity_size,
                    am.registration_date,
                    am.acnc_town_city,
                    am.acnc_state,
                    am.acnc_postcode,
                    am.acnc_website,
                    am.advances_religion,
                    am.match_method AS acnc_match_method,
                    am.match_score AS acnc_match_score
                FROM enrich.churches_enrichment ce
                LEFT JOIN enrich.acnc_matches am ON am.church_id = ce.church_id
                """
            )
        else:
            conn.execute("CREATE TABLE main.churches_enrichment AS SELECT * FROM enrich.churches_enrichment")
            print("    (no acnc_matches table; skipped ACNC join)")
        n = conn.execute("SELECT COUNT(*) FROM churches_enrichment").fetchone()[0]
        print(f"    {n} rows")

        # Helpful indices for the joins Power BI will perform.
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sermons_enrichment_sid ON sermons_enrichment(sermon_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_churches_enrichment_cid ON churches_enrichment(church_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_dim_date_enriched_date ON dim_date_enriched(date)")
        conn.execute("DETACH DATABASE enrich")
        conn.commit()
    print("done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
