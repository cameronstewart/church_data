#!/usr/bin/env bash
# Periodic DB rollup showing what the running pipeline has added.
# Emits one multi-line event every ${INTERVAL} seconds.
#
# Usage: scripts/pipeline-rollup.sh [INTERVAL_SECONDS]  (default 120)
set -u
INTERVAL=${1:-120}

while true; do
  ts=$(date +%H:%M:%S)
  uv run --quiet python - <<PY
from church_data import db
with db.connect() as conn:
    # Sites crawled in the last 2 hours (this run + lingering prior runs)
    row = conn.execute("""
        SELECT
          SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS ok,
          SUM(CASE WHEN status='partial' THEN 1 ELSE 0 END) AS partial,
          SUM(CASE WHEN status='no_pages' THEN 1 ELSE 0 END) AS empty,
          SUM(CASE WHEN status='error' THEN 1 ELSE 0 END) AS err
        FROM site_crawls
        WHERE last_attempt_at >= datetime('now','-2 hours')
    """).fetchone()
    print(f"[rollup $ts] crawl(2h): ok={row['ok'] or 0} partial={row['partial'] or 0} "
          f"empty={row['empty'] or 0} error={row['err'] or 0}")

    row = conn.execute("""
        SELECT COUNT(*) AS n_links, COUNT(DISTINCT church_id) AS n_churches
        FROM site_links
        WHERE first_seen_at >= datetime('now','-2 hours')
    """).fetchone()
    print(f"[rollup $ts] site_links(2h): +{row['n_links']} rows across {row['n_churches']} churches")

    # Feed resolution outcomes (all time but status moves over time)
    rows = conn.execute("""
        SELECT kind, resolve_status, COUNT(*) AS n
        FROM site_links
        WHERE resolved_at >= datetime('now','-2 hours')
        GROUP BY kind, resolve_status
        ORDER BY kind, n DESC
    """).fetchall()
    if rows:
        parts = [f"{r['kind']}/{r['resolve_status']}={r['n']}" for r in rows]
        print(f"[rollup $ts] resolve(2h): {' '.join(parts)}")

    # Sermons ingested
    row = conn.execute("""
        SELECT COUNT(*) AS n, MIN(sermon_date) AS earliest, MAX(sermon_date) AS latest
        FROM sermons WHERE created_at >= datetime('now','-2 hours')
    """).fetchone()
    print(f"[rollup $ts] sermons(2h): +{row['n'] or 0}"
          + (f"  range {row['earliest']} -> {row['latest']}" if row['n'] else ""))

    # Top-3 churches by sermons added
    rows = conn.execute("""
        SELECT c.name, COUNT(*) AS n
        FROM sermons s JOIN churches c ON c.id = s.church_id
        WHERE s.created_at >= datetime('now','-2 hours')
        GROUP BY c.id ORDER BY n DESC LIMIT 3
    """).fetchall()
    for r in rows:
        print(f"[rollup $ts]   +{r['n']:>4d} sermons  {r['name'][:55]}")
PY
  sleep "$INTERVAL"
done
