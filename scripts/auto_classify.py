"""Auto-classify unknown church feeds using name pattern matching.

Identifies Australian churches by city/suburb names, state indicators,
known church networks, and denomination keywords. Marks clearly
non-Australian feeds accordingly.

Usage:
    python scripts/auto_classify.py [--dry-run] [--geocode]
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

_src = str(Path(__file__).resolve().parent.parent / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from church_data import config

# -----------------------------------------------------------------------
# Australian location patterns
# -----------------------------------------------------------------------

# Map: lowercase location keyword -> (city, state)
AU_LOCATIONS: dict[str, tuple[str, str]] = {
    # NSW
    "sydney": ("Sydney", "NSW"),
    "wollongong": ("Wollongong", "NSW"),
    "newcastle": ("Newcastle", "NSW"),
    "north epping": ("North Epping", "NSW"),
    "epping": ("Epping", "NSW"),
    "ashfield": ("Ashfield", "NSW"),
    "haberfield": ("Haberfield", "NSW"),
    "west hoxton": ("West Hoxton", "NSW"),
    "liverpool": ("Liverpool", "NSW"),
    "central coast": ("Central Coast", "NSW"),
    "willoughby": ("Willoughby", "NSW"),
    "rouse hill": ("Rouse Hill", "NSW"),
    "pittwater": ("Pittwater", "NSW"),
    "north lakes": ("North Lakes", "NSW"),
    "hills": ("Hills District", "NSW"),
    "kingscliff": ("Kingscliff", "NSW"),
    "bermagui": ("Bermagui", "NSW"),
    "albion park": ("Albion Park", "NSW"),
    "enfield": ("Enfield", "NSW"),
    "st johns diamond creek": ("Diamond Creek", "VIC"),
    # VIC
    "melbourne": ("Melbourne", "VIC"),
    "geelong": ("Geelong", "VIC"),
    "ballarat": ("Ballarat", "VIC"),
    "bendigo": ("Bendigo", "VIC"),
    "surf coast": ("Surf Coast", "VIC"),
    "whittington": ("Whittington", "VIC"),
    "armstrong creek": ("Armstrong Creek", "VIC"),
    "caroline springs": ("Caroline Springs", "VIC"),
    "carrum downs": ("Carrum Downs", "VIC"),
    "surrey hills": ("Surrey Hills", "VIC"),
    "gisborne": ("Gisborne", "VIC"),
    "wangaratta": ("Wangaratta", "VIC"),
    "syndal": ("Syndal", "VIC"),
    "kerang": ("Kerang", "VIC"),
    "pakenham": ("Pakenham", "VIC"),
    "colac": ("Colac", "VIC"),
    "southern river": ("Southern River", "WA"),
    # QLD
    "brisbane": ("Brisbane", "QLD"),
    "gold coast": ("Gold Coast", "QLD"),
    "sunshine coast": ("Sunshine Coast", "QLD"),
    "cairns": ("Cairns", "QLD"),
    "townsville": ("Townsville", "QLD"),
    "toowoomba": ("Toowoomba", "QLD"),
    "mackenzie": ("Mackenzie", "QLD"),
    "ormeau": ("Ormeau", "QLD"),
    "logan": ("Logan", "QLD"),
    "redlands": ("Redlands", "QLD"),
    "atherton": ("Atherton", "QLD"),
    "burdekin": ("Burdekin", "QLD"),
    "mermaid beach": ("Mermaid Beach", "QLD"),
    "coolangatta": ("Coolangatta", "QLD"),
    "chinchilla": ("Chinchilla", "QLD"),
    "maryborough": ("Maryborough", "QLD"),
    "southport": ("Southport", "QLD"),
    "golden grove": ("Golden Grove", "SA"),
    # WA
    "perth": ("Perth", "WA"),
    "fremantle": ("Fremantle", "WA"),
    "geraldton": ("Geraldton", "WA"),
    "kalamunda": ("Kalamunda", "WA"),
    "morley": ("Morley", "WA"),
    # SA
    "adelaide": ("Adelaide", "SA"),
    "kurralta park": ("Kurralta Park", "SA"),
    "aberfoyle park": ("Aberfoyle Park", "SA"),
    "hallett cove": ("Hallett Cove", "SA"),
    # TAS
    "hobart": ("Hobart", "TAS"),
    "launceston": ("Launceston", "TAS"),
    "ulverstone": ("Ulverstone", "TAS"),
    "legana": ("Legana", "TAS"),
    # NT
    "darwin": ("Darwin", "NT"),
    # ACT
    "canberra": ("Canberra", "ACT"),
    "hawker": ("Hawker", "ACT"),
    # Additional suburbs/locations
    "lindisfarne": ("Lindisfarne", "TAS"),
    "kenmore": ("Kenmore", "QLD"),
    "kingston": ("Kingston", "TAS"),
    "chelsea": ("Chelsea", "VIC"),
    "islington": ("Islington", "NSW"),
    "port city": ("Port Macquarie", "NSW"),
    "stairway": ("Stairway", "VIC"),  # Stairway Church is in Melbourne
    "north lakes": ("North Lakes", "QLD"),  # fix: North Lakes is QLD, not NSW
    # Cross-state
    "wagga wagga": ("Wagga Wagga", "NSW"),
    "noosa": ("Noosa", "QLD"),
    "aus ": ("", ""),  # "Aus" prefix indicates Australian
}

# State abbreviations and names that confirm Australian origin
AU_STATE_PATTERNS = re.compile(
    r"\b(NSW|VIC|QLD|WA|SA|TAS|NT|ACT|Australia|Australian)\b", re.IGNORECASE
)

# Known Australian church networks
AU_NETWORKS: dict[str, tuple[str | None, str | None]] = {
    # pattern -> (denomination, default_state)
    "city on a hill": ("Non-denominational", "VIC"),
    "gateway": (None, "QLD"),  # Gateway Church is a QLD multi-site
    "seeds ": ("Anglican", "SA"),  # Seeds churches are Anglican SA
    "hillsong": ("Pentecostal", "NSW"),
    "neuma": ("Pentecostal", "VIC"),
    "elevation church": ("Pentecostal", None),
    "c3 church": ("Pentecostal", None),
    "newlife church": ("Non-denominational", None),
}

# Non-Australian location indicators
NON_AU_PATTERNS = re.compile(
    r"\b("
    r"San Jose|San Antonio|Houston|LA\b|Los Angeles|Colorado Springs|Nashville"
    r"|Florida|Iowa|Missouri|Oregon|Michigan|Connecticut|Virginia|Texas"
    r"|Barbourville|Centralia|Goldsboro|Spartanburg|New Bern|El Dorado"
    r"|Kalamazoo|Bluffton|Mason City|Machias|Honolulu|Maineville|Haslet"
    r"|Little Rock|Moses Lake|Bethel Baptist Church Ellison Bay"
    r"|Calgary|Cornwall|BC Canada|NZ\b|New Zealand"
    r"|South Africa|Amanzimtoti|Uitenhage|Iceland|Washington, D\.C\."
    r"|Simi Valley|Winter Garden|Salmon Arm|Grande Prairie|Ann Arbor"
    r"|Roanoke|Columbia|Akron|Fort Smith|Harrisburg|Crawley"
    r"|Beaver Dam|Salem OR|Diamond Creek"
    r")\b",
    re.IGNORECASE,
)

# Podcast/media/non-church indicators
NON_CHURCH_PATTERNS = re.compile(
    r"\b("
    r"EWTN|KFUO Radio|Radio\b|Show$|Show\s"
    r"|WW1|Horror|Crime|Real Estate|Laptop|BBQ|Movies"
    r"|Flat Earth|Cocktails|Haunted|Public Figures"
    r"|Menzies Research|Herald Sun|Arts Nexus"
    r"|Waking Up with|DOGS$|ANN Profiles"
    r"|Forgotten Australia|The Cult|Credlin"
    r"|Culture Show|Let Me Be Frank"
    r"|Good Sauce|Modern Wisdom|The Profile"
    r"|Chip Lunch|In Black and White"
    r"|Vatican Insider|Catholic 4 Redneck"
    r"|Left After Breakfast|Banned Books"
    r"|Mental Reps|The Closet Family"
    r"|Dead Presbyterians|Real Men Talk"
    r"|The One Thing$|Urban Voices"
    r"|Coffee with|NXR Podcast"
    r"|Dirty Little|Bad Fruit"
    r"|Stuck in the Middle|The Unmade"
    r")\b",
    re.IGNORECASE,
)

# Denomination detection from name
DENOM_PATTERNS: list[tuple[str, str]] = [
    (r"\bBaptist\b", "Baptist"),
    (r"\bAnglican\b", "Anglican"),
    (r"\bPresbyterian\b", "Presbyterian"),
    (r"\bUniting\b", "Uniting"),
    (r"\bLutheran\b", "Lutheran"),
    (r"\bCatholic\b", "Catholic"),
    (r"\bChurch of Christ\b", "Churches of Christ"),
    (r"\bChristian Reformed\b", "Reformed"),
    (r"\bReformed\b", "Reformed"),
    (r"\bSalvation Army\b", "Salvation Army"),
    (r"\bAdventist\b|SDA\b", "Seventh-day Adventist"),
    (r"\bVineyard\b", "Vineyard"),
    (r"\bPentecostal\b|\bACC\b|\bC3\b|\bHillsong\b|\bNeuma\b", "Pentecostal"),
]


def _detect_denomination(name: str) -> str | None:
    for pattern, denom in DENOM_PATTERNS:
        if re.search(pattern, name, re.IGNORECASE):
            return denom
    return None


def _detect_au_location(name: str) -> tuple[str | None, str | None]:
    """Try to detect Australian city and state from the feed name."""
    name_lower = name.lower()

    # Check explicit state patterns
    m = AU_STATE_PATTERNS.search(name)
    state_hint = m.group(1).upper() if m else None
    if state_hint in ("AUSTRALIA", "AUSTRALIAN"):
        state_hint = None  # useful as AU indicator but not a state

    # Check location keywords (longest match first)
    for keyword in sorted(AU_LOCATIONS.keys(), key=len, reverse=True):
        if keyword in name_lower:
            city, state = AU_LOCATIONS[keyword]
            return city, state_hint or state

    return None, state_hint


def classify_church(church_id: int, name: str) -> dict | None:
    """Classify a single church feed. Returns update dict or None if ambiguous."""

    # Check non-church patterns first
    if NON_CHURCH_PATTERNS.search(name):
        return {"feed_type": "podcast"}

    # "Podcast" in name without church/sermon/denomination indicators = podcast
    has_podcast = re.search(r"\bPodcast\b", name, re.IGNORECASE)
    has_church_signal = re.search(
        r"\b(Church|Sermon|Baptist|Anglican|Presbyterian|Uniting|Lutheran"
        r"|Catholic|Reformed|Adventist|Salvation|Chapel)\b",
        name, re.IGNORECASE,
    )
    has_au_loc = _detect_au_location(name)[0] is not None or AU_STATE_PATTERNS.search(name)
    if has_podcast and not has_church_signal and not has_au_loc:
        return {"feed_type": "podcast"}

    # Check non-Australian patterns
    if NON_AU_PATTERNS.search(name):
        return {"feed_type": "non_australian"}

    # Check Australian network patterns
    name_lower = name.lower()
    for network, (denom, default_state) in AU_NETWORKS.items():
        if network in name_lower:
            city, state = _detect_au_location(name)
            return {
                "feed_type": "australian_church",
                "denomination": denom or _detect_denomination(name) or "Non-denominational",
                "city": city,
                "state": state or default_state,
            }

    # Check for Australian location
    city, state = _detect_au_location(name)
    has_au_indicator = AU_STATE_PATTERNS.search(name) is not None

    if city or has_au_indicator:
        return {
            "feed_type": "australian_church",
            "denomination": _detect_denomination(name) or "Non-denominational",
            "city": city,
            "state": state,
        }

    # If name contains sermon/church keywords but no location clue,
    # it's ambiguous -- leave as unknown
    return None


def classify_by_url(church_id: int, name: str, url: str) -> dict | None:
    """Classify based on the RSS feed URL. Australian domains are strong signals."""
    if not url:
        return None

    # .com.au / .org.au / .net.au domains
    if re.search(r'\.(?:com|org|net|edu)\.au[/?\s]', url + " "):
        return {
            "feed_type": "australian_church",
            "denomination": _detect_denomination(name) or "Non-denominational",
        }

    # Known Australian platforms
    au_platforms = ["newfrontdoor.org", "faithfm.com.au"]
    for platform in au_platforms:
        if platform in url:
            return {
                "feed_type": "australian_church",
                "denomination": _detect_denomination(name) or "Non-denominational",
            }

    return None


GEOCACHE_PATH = config.DATA_DIR / "geocode_cache.json"


def _geocode(city: str, state: str, country: str = "Australia") -> tuple[float, float] | None:
    import urllib.request
    import urllib.parse

    cache = json.loads(GEOCACHE_PATH.read_text()) if GEOCACHE_PATH.exists() else {}
    key = f"{city}, {state}, {country}"
    if key in cache:
        loc = cache[key]
        return (loc["lat"], loc["lon"]) if loc else None

    query = urllib.parse.urlencode({"q": key, "format": "json", "limit": 1})
    url = f"https://nominatim.openstreetmap.org/search?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": "church-data-classify/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
    except Exception as exc:
        print(f"  Geocode failed for {key}: {exc}")
        return None

    if data:
        lat, lon = float(data[0]["lat"]), float(data[0]["lon"])
        cache[key] = {"lat": lat, "lon": lon}
        GEOCACHE_PATH.write_text(json.dumps(cache, indent=2, ensure_ascii=False))
        time.sleep(1)
        return lat, lon

    cache[key] = None
    GEOCACHE_PATH.write_text(json.dumps(cache, indent=2, ensure_ascii=False))
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Auto-classify unknown church feeds")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--geocode", action="store_true")
    args = parser.parse_args()

    conn = sqlite3.connect(str(config.DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000;")

    rows = conn.execute(
        "SELECT id, name FROM churches WHERE feed_type = 'unknown' ORDER BY id"
    ).fetchall()

    classified = {"australian_church": 0, "non_australian": 0, "podcast": 0, "unknown": 0}

    for row in rows:
        result = classify_church(row["id"], row["name"])
        if result is None:
            # Try URL-based classification
            feed_url = conn.execute(
                "SELECT rss_feed_url FROM churches WHERE id = ?", (row["id"],)
            ).fetchone()
            if feed_url:
                result = classify_by_url(row["id"], row["name"], feed_url["rss_feed_url"])
        if result is None:
            classified["unknown"] += 1
            continue

        feed_type = result["feed_type"]
        classified[feed_type] += 1

        updates = {"feed_type": feed_type}
        if result.get("denomination"):
            updates["denomination"] = result["denomination"]
        if result.get("city"):
            updates["city"] = result["city"]
        if result.get("state"):
            updates["state"] = result["state"]

        if args.dry_run:
            print(f"  [DRY RUN] #{row['id']} {row['name']}: {updates}")
        else:
            set_clause = ", ".join(f"{k} = ?" for k in updates)
            params = list(updates.values()) + [row["id"]]
            conn.execute(
                f"UPDATE churches SET {set_clause}, updated_at = datetime('now') WHERE id = ?",
                params,
            )
            print(f"  #{row['id']} {row['name']}: {updates}")

    if not args.dry_run:
        conn.commit()

    # Geocode newly located Australian churches
    if args.geocode:
        print("\nGeocoding...")
        geo_rows = conn.execute(
            "SELECT id, name, city, state, country FROM churches "
            "WHERE feed_type = 'australian_church' AND lat IS NULL "
            "AND city IS NOT NULL AND city != ''"
        ).fetchall()
        geocoded = 0
        for r in geo_rows:
            result = _geocode(r["city"], r["state"], r["country"] or "Australia")
            if result:
                lat, lon = result
                if not args.dry_run:
                    conn.execute(
                        "UPDATE churches SET lat = ?, lon = ?, updated_at = datetime('now') WHERE id = ?",
                        (lat, lon, r["id"]),
                    )
                    print(f"  Geocoded #{r['id']} {r['name']}: {lat}, {lon}")
                else:
                    print(f"  [DRY RUN] Geocode #{r['id']} {r['name']}: {lat}, {lon}")
                geocoded += 1
        if not args.dry_run:
            conn.commit()
        print(f"Geocoded {geocoded} churches.")

    conn.close()
    print(f"\nClassification: {classified}")
    print(f"Total processed: {sum(classified.values())}")


if __name__ == "__main__":
    main()
