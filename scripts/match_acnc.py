"""Match churches to the ACNC Charity Register.

Input:
    data/seeds/acnc_register.csv    - ACNC bulk register
    data/church_data.db             - churches table (read-only)

Output:
    data/church_data_enriched.db    - acnc_matches table with columns
        church_id, abn, charity_legal_name, acnc_charity_size,
        registration_date, acnc_town_city, acnc_state, acnc_postcode,
        acnc_website, advances_religion, match_method, match_score

Match strategy:
    1. Exact website-domain hit against ACNC Charity_Website (score 100).
    2. Fuzzy name match (RapidFuzz WRatio) within the same state (score ~[85,99]).
    3. Fuzzy name match ignoring state, as a fallback (score >=90).
    Lower scores are dropped.
"""

from __future__ import annotations

import csv
import re
import sqlite3
import sys
from pathlib import Path

from rapidfuzz import fuzz, process

ROOT = Path(__file__).parent.parent
ACNC_CSV = ROOT / "data" / "seeds" / "acnc_register.csv"
CHURCHES_DB = ROOT / "data" / "church_data.db"
ENRICH_DB = ROOT / "data" / "church_data_enriched.db"

# Tokens we strip when normalising church / charity names. These are generic
# "what the feed is about" words, not identifying markers. We deliberately
# keep denomination words (baptist, anglican, ...) because they discriminate.
_NOISE_TOKENS = {
    "sermons", "sermon", "podcast", "podcasts", "messages", "audio",
    "talks", "series", "the", "a", "at", "of", "&", "and", "by",
    "inc", "incorporated", "limited", "ltd", "pty", "church", "churches",
    "ministry", "ministries",
}

# Domains that host many unrelated podcasts/feeds - a domain match here
# means nothing about the charity identity.
_GENERIC_HOSTING_DOMAINS = {
    "soundcloud.com", "podbean.com", "simplecast.com", "libsyn.com",
    "buzzsprout.com", "anchor.fm", "spreaker.com", "transistor.fm",
    "captivate.fm", "podtrac.com", "fireside.fm", "feedburner.com",
    "megaphone.fm", "omny.fm", "sermonaudio.com", "sermons.io",
    "spotify.com", "apple.com", "google.com", "youtube.com",
    "vimeo.com", "wordpress.com", "blogspot.com", "wixsite.com",
    "squarespace.com", "github.io", "netlify.app", "vercel.app",
    "feeds.acast.com", "acast.com", "rss.com",
}


def norm_domain(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip().lower()
    if not url:
        return None
    m = re.match(r"(?:https?://)?(?:www\.)?([^/?#\s]+)", url)
    if not m:
        return None
    dom = m.group(1).rstrip(".")
    for sub in ("podcast.", "feeds.", "rss.", "audio.", "shop."):
        if dom.startswith(sub):
            dom = dom[len(sub):]
            break
    if dom in _GENERIC_HOSTING_DOMAINS:
        return None
    return dom or None


def norm_name(s: str | None) -> str:
    if not s:
        return ""
    s = s.lower()
    s = re.sub(r"[’'`]", "", s)  # drop apostrophes
    s = re.sub(r"[^a-z0-9]+", " ", s)
    tokens = [t for t in s.split() if t and t not in _NOISE_TOKENS]
    return " ".join(tokens)


def load_acnc(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            if (r.get("Advancing_Religion") or "").strip().upper() == "Y":
                rows.append(r)
    return rows


def main() -> int:
    if not ACNC_CSV.exists():
        print(f"ACNC register not found: {ACNC_CSV}", file=sys.stderr)
        return 1
    print(f"loading ACNC register...")
    acnc = load_acnc(ACNC_CSV)
    print(f"  {len(acnc)} religious charities")

    # Domain index (first ACNC row wins on duplicate)
    by_domain: dict[str, dict] = {}
    for a in acnc:
        for website in (a.get("Charity_Website"),):
            d = norm_domain(website)
            if d and d not in by_domain:
                by_domain[d] = a

    # Name index grouped by state (+ a global list for fallback)
    by_state: dict[str, list[tuple[str, dict]]] = {}
    global_names: list[tuple[str, dict]] = []
    for a in acnc:
        state = (a.get("State") or "").strip().upper()
        nn = norm_name(a.get("Charity_Legal_Name"))
        if not nn:
            continue
        entry = (nn, a)
        by_state.setdefault(state, []).append(entry)
        global_names.append(entry)
        # Also index "Other_Organisation_Names" if present (often trading names)
        for alt in (a.get("Other_Organisation_Names") or "").split(";"):
            alt_nn = norm_name(alt)
            if alt_nn and alt_nn != nn:
                entry_alt = (alt_nn, a)
                by_state.setdefault(state, []).append(entry_alt)
                global_names.append(entry_alt)

    print(f"  indexed {len(by_domain)} domains, {len(global_names)} names across {len(by_state)} states")

    src = sqlite3.connect(f"file:{CHURCHES_DB}?mode=ro", uri=True)
    churches = [
        dict(id=r[0], name=r[1], website=r[2], state=r[3])
        for r in src.execute("SELECT id, name, website, state FROM churches")
    ]
    src.close()
    print(f"  {len(churches)} churches to match")

    matched_website = matched_name_state = matched_name_global = 0
    unmatched = 0
    results: list[tuple] = []

    for c in churches:
        cid = c["id"]
        cstate = (c["state"] or "").strip().upper()
        cdom = norm_domain(c["website"])
        cname_n = norm_name(c["name"])

        hit: dict | None = None
        method: str = "none"
        score: float = 0.0

        if cdom and cdom in by_domain:
            hit = by_domain[cdom]
            method = "website"
            score = 100.0
            matched_website += 1
        elif cname_n and len(cname_n) >= 8:
            # State-scoped fuzzy match. Require the church to have a state
            # assigned; otherwise fall through to the higher-bar global pass.
            if cstate:
                pool = by_state.get(cstate, [])
                if pool:
                    best = process.extractOne(
                        cname_n,
                        [p[0] for p in pool],
                        scorer=fuzz.token_sort_ratio,
                        score_cutoff=92,
                    )
                    if best:
                        _, score, idx = best
                        hit = pool[idx][1]
                        method = "name_state"
                        matched_name_state += 1

            if not hit:
                # Global fallback with a much higher bar.
                best = process.extractOne(
                    cname_n,
                    [p[0] for p in global_names],
                    scorer=fuzz.token_sort_ratio,
                    score_cutoff=96,
                )
                if best:
                    _, score, idx = best
                    hit = global_names[idx][1]
                    method = "name_global"
                    matched_name_global += 1

        if hit is None:
            unmatched += 1
            results.append((cid, None, None, None, None, None, None, None, None, 0, "none", 0.0))
            continue

        results.append(
            (
                cid,
                hit.get("ABN") or None,
                hit.get("Charity_Legal_Name") or None,
                hit.get("Charity_Size") or None,
                hit.get("Registration_Date") or None,
                hit.get("Town_City") or None,
                hit.get("State") or None,
                hit.get("Postcode") or None,
                hit.get("Charity_Website") or None,
                1 if (hit.get("Advancing_Religion") or "").upper() == "Y" else 0,
                method,
                round(score, 2),
            )
        )

    print(
        f"\nmatches: website={matched_website}  name_state={matched_name_state}  "
        f"name_global={matched_name_global}  unmatched={unmatched}"
    )

    out = sqlite3.connect(ENRICH_DB, timeout=60)
    out.execute("PRAGMA busy_timeout = 60000")
    out.execute("DROP TABLE IF EXISTS acnc_matches")
    out.execute(
        """
        CREATE TABLE acnc_matches (
            church_id INTEGER PRIMARY KEY,
            abn TEXT,
            charity_legal_name TEXT,
            acnc_charity_size TEXT,
            registration_date TEXT,
            acnc_town_city TEXT,
            acnc_state TEXT,
            acnc_postcode TEXT,
            acnc_website TEXT,
            advances_religion INTEGER,
            match_method TEXT,
            match_score REAL
        )
        """
    )
    out.executemany(
        "INSERT INTO acnc_matches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        results,
    )
    out.commit()
    out.close()
    print(f"\nwrote acnc_matches ({len(results)} rows) to {ENRICH_DB}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
