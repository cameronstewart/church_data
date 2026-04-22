"""Backfill church metadata from curated YAML and geocode new locations.

Usage:
    python scripts/backfill_metadata.py [--geocode] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

import yaml

# Ensure src is importable
_src = str(Path(__file__).resolve().parent.parent / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from church_data import config

BACKFILL_PATH = Path(__file__).resolve().parent.parent / "data" / "seeds" / "church_backfill.yml"
GEOCACHE_PATH = config.DATA_DIR / "geocode_cache.json"


def _load_geocache() -> dict:
    if GEOCACHE_PATH.exists():
        return json.loads(GEOCACHE_PATH.read_text())
    return {}


def _save_geocache(cache: dict) -> None:
    GEOCACHE_PATH.write_text(json.dumps(cache, indent=2, ensure_ascii=False))


def _geocode(city: str, state: str, country: str = "Australia") -> tuple[float, float] | None:
    """Geocode a location using Nominatim, with caching and rate limiting."""
    import urllib.request
    import urllib.parse

    cache = _load_geocache()
    key = f"{city}, {state}, {country}"
    if key in cache:
        loc = cache[key]
        if loc:
            return loc["lat"], loc["lon"]
        return None

    query = urllib.parse.urlencode({
        "q": key,
        "format": "json",
        "limit": 1,
    })
    url = f"https://nominatim.openstreetmap.org/search?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": "church-data-backfill/1.0"})

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
    except Exception as exc:
        print(f"  Geocode failed for {key}: {exc}")
        return None

    if data:
        lat, lon = float(data[0]["lat"]), float(data[0]["lon"])
        cache[key] = {"lat": lat, "lon": lon}
        _save_geocache(cache)
        time.sleep(1)  # respect Nominatim rate limit
        return lat, lon

    cache[key] = None
    _save_geocache(cache)
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill church metadata")
    parser.add_argument("--geocode", action="store_true", help="Geocode newly located churches")
    parser.add_argument("--dry-run", action="store_true", help="Preview without writing")
    args = parser.parse_args()

    backfill = yaml.safe_load(BACKFILL_PATH.read_text())
    churches = backfill["churches"]

    conn = sqlite3.connect(str(config.DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000;")

    # Add feed_type column if missing
    cols = {row[1] for row in conn.execute("PRAGMA table_info(churches)").fetchall()}
    if "feed_type" not in cols:
        print("Adding feed_type column to churches table...")
        if not args.dry_run:
            conn.execute("ALTER TABLE churches ADD COLUMN feed_type TEXT DEFAULT 'unknown';")
            conn.commit()

    updated = 0
    geocoded = 0

    for church_id, meta in churches.items():
        church_id = int(church_id)
        row = conn.execute("SELECT * FROM churches WHERE id = ?", (church_id,)).fetchone()
        if not row:
            print(f"  WARNING: church id {church_id} not found in database, skipping")
            continue

        name = row["name"]
        updates = {}
        params = []

        # feed_type
        if meta.get("feed_type"):
            updates["feed_type"] = meta["feed_type"]

        # denomination (only overwrite if currently empty)
        if meta.get("denomination") and not row["denomination"]:
            updates["denomination"] = meta["denomination"]

        # city/state (only overwrite if currently empty)
        if meta.get("city") and not row["city"]:
            updates["city"] = meta["city"]
        if meta.get("state") and not row["state"]:
            updates["state"] = meta["state"]

        if not updates:
            continue

        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [church_id]

        if args.dry_run:
            print(f"  [DRY RUN] #{church_id} {name}: {updates}")
        else:
            conn.execute(
                f"UPDATE churches SET {set_clause}, updated_at = datetime('now') WHERE id = ?",
                params,
            )
            print(f"  Updated #{church_id} {name}: {updates}")
        updated += 1

    if not args.dry_run:
        conn.commit()

    # Geocode churches that now have city/state but lack lat/lon
    if args.geocode:
        print("\nGeocoding newly located churches...")
        rows = conn.execute(
            "SELECT id, name, city, state, country FROM churches "
            "WHERE lat IS NULL AND city IS NOT NULL AND city != ''"
        ).fetchall()
        for row in rows:
            result = _geocode(row["city"], row["state"], row["country"] or "Australia")
            if result:
                lat, lon = result
                if args.dry_run:
                    print(f"  [DRY RUN] #{row['id']} {row['name']}: {lat}, {lon}")
                else:
                    conn.execute(
                        "UPDATE churches SET lat = ?, lon = ?, updated_at = datetime('now') WHERE id = ?",
                        (lat, lon, row["id"]),
                    )
                    print(f"  Geocoded #{row['id']} {row['name']}: {lat}, {lon}")
                geocoded += 1
            else:
                print(f"  Could not geocode #{row['id']} {row['name']}")

        if not args.dry_run:
            conn.commit()

    conn.close()
    print(f"\nDone. Updated {updated} churches, geocoded {geocoded} locations.")


if __name__ == "__main__":
    main()
