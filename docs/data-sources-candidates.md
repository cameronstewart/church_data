# Candidate external data sources for engagement & attendance signal

**Reviewed:** 2026-04-21

Follow-up to `docs/pew-methodology-review.md`. Attendance and visitor-level
data for AU churches is not available through any single free API.
Building it up requires stitching several partial sources together. This
note works through six candidate sources, each with its access path, its
current state in this repo, what it would actually add to the pipeline,
and a recommendation.

Ranking summary (strongest to weakest fit):

1. YouTube Data API engagement stats — extend existing module, free.
2. ACARA My School — ABN-linked community-reach signal, free.
3. Sydney Anglican / denomination-published statistics — authoritative
   attendance, one scraper per denomination.
4. NCLS — gold-standard congregation-level data, but gated.
5. Wayback Machine / Common Crawl — dead-church detection & historical
   staff diffs, cheap to integrate but Phase 3 value.
6. Microsoft AU Building Footprints + OSM buildings — seat-capacity
   denominator, nice-to-have normalisation.

---

## 1. YouTube Data API — engagement stats on the existing module

**What it adds.** `src/church_data/discovery/youtube.py` already resolves
church-owned YouTube channels to `UC...` channel IDs and builds Atom
feed URLs. The engagement-stats extension calls `channels.list` with
`part=statistics` to pull `subscriberCount`, `viewCount`, `videoCount`
per channel, and optionally `videos.list` for per-video view counts.
Direct engagement proxy for the subset of churches with a YouTube
presence.

**Access.** Free. Default 10,000 quota units/day per project;
`channels.list` and `videos.list` cost 1 unit each, so ~10,000
channel reads/day is the practical cap without a quota-extension
request. `search.list` costs 100 units (capped at ~100/day), so keep
discovery via feed resolution rather than search.

**Licensing.** YouTube API Terms permit storing basic public channel
stats. Do not store user identifiers, viewer data, or video content
itself.

**Current state.** Partial. Feed-URL resolution is done; statistics
enrichment is not.

**Effort.** Low (~1 day). New column set on the `channels` / `feeds`
table: `subscriber_count`, `view_count`, `video_count`, `fetched_at`.
Nightly refresh job.

**Recommendation.** Do this first. Lowest-effort, highest-engagement-
signal per dollar, and it piggybacks on existing code.

---

## 2. ACARA My School — affiliated-school enrolment linkage

**What it adds.** Many AU churches operate or sponsor affiliated
schools (Anglican, Catholic, Lutheran, Christian Schools Australia,
Adventist). ACARA publishes school-level data free. Linking
`church -> affiliated school -> enrolment` is a community-reach
signal no current source in this repo captures and none of the US
methodology (Pew) has an analog for.

**Access.** Two free public downloads, no application required:

- **School Profile** (Excel, 2008-2025, one file per year). Fields
  include enrolments (FTE), ICSEA, LBOTE, SEA, sector.
- **School Location** (Excel, 2008-2025). Lat/lon, LGA, school name.

Both distributed as Excel only (no API, no JSON). Licensed under
My School terms of use; requires attribution and compliance with
ACARA Data Access Protocols (secure storage, AU-based cloud if
cloud-hosted).

More detailed datasets (NAPLAN, attendance, finance) require a
formal application — out of scope for the first pass.

**Current state.** Absent.

**Effort.** Moderate. One-time downloader (like
`scripts/fetch_acnc_ais.py`) + Excel-to-CSV conversion + fuzzy name
match against ACNC charity register (school operator ABN ≠ parish
ABN, so matching is on legal-name + postcode + website domain).
Load into new `schools` + `church_schools` tables in SQLite.

**Recommendation.** High-value. Do after YouTube stats. Unique
signal, zero licence cost, aligns with the existing ACNC pipeline.

---

## 3. Denomination-published statistics — authoritative attendance

**What it adds.** The denominations that bother to collect their own
attendance stats do so more reliably than any external source. A
single scraper per denomination gives a per-parish / per-congregation
attendance count that is as close to ground truth as AU offers
outside NCLS participation.

**Authoritative sources per denomination:**

- **Anglican Diocese of Sydney** — publishes parish "Mission Property
  Statistics" / attendance reporting annually. Historically available
  via the diocesan website (direct URL changes between reporting
  years; discover via the Sydney Anglicans Year Book index).
- **Catholic Church** — `thecatholicdirectory.com.au` lists every
  parish, clergy, Mass times. Annual *Catholic Directory* (paid
  print publication) adds Mass-attendance estimates.
- **Uniting Church** — `assembly.uca.org.au` publishes national
  congregational statistics annually.
- **Baptist Union (state bodies)** — NSW/ACT, VIC, QLD publish
  annual reports with congregation counts; linked from each state
  body's website.
- **Presbyterian Church of Australia (state assemblies)** — annual
  reports with congregation stats, presbytery by presbytery.

**Access.** Heterogeneous. Most are PDF or HTML tables; a few sit
behind login walls for denomination members. Licensing varies by
body; attribution generally sufficient for research use, formal
requests advisable for sensitive data.

**Current state.** Absent. `data/seeds/denominations.yml` seeds
*directory* crawls only (member-church URL extraction); none of
the statistics pages are scraped.

**Effort.** High in aggregate, low per denomination. Each scraper
is small but heterogeneous. Start with Sydney Anglican (clean
structure, highest sermon-feed overlap with Phase 1) and Uniting
(national, single source).

**Recommendation.** Build one scraper (Sydney Anglican), prove the
join path against the existing `churches` table, then evaluate
whether to extend to other denominations. Avoid building all five
at once.

---

## 4. NCLS (National Church Life Survey)

**What it adds.** Australia's gold-standard congregation-level
survey. ~30 years of history, last national wave 2021, next wave
late 2026. Participant churches get a per-congregation "Profile of
results" covering attendance, demographics, involvement,
satisfaction, belief.

**Access.**

- **Public:** *Church Pulse Check* report (2021-2024), aggregated
  findings in their publications section, headline stats on the
  website. No per-congregation data in the free tier.
- **Participant feedback:** per-congregation results delivered via
  "My NCLS Admin" login — only to churches that completed the
  survey. Not a public or research-accessible path.
- **Licensed micro-data:** available to bona fide researchers
  under formal agreement with NCLS Research. Not openly priced;
  negotiated case-by-case. This is the interesting tier.

**Current state.** Partial only in a trivial sense:
`data/ncls.org.au_domains_2026-04-20/` contains DNS + subdomain
recon output, not any survey data. No ingest code, no licensing
relationship.

**Effort.** Low to integrate *public* findings (copy aggregated
stats into the dashboard narrative). High to integrate
*participant* or *licensed* data — requires a formal research
agreement with NCLS, probably a named researcher / institution,
and data-handling controls.

**Recommendation.** Two-track. Short term: use the free public
aggregates as dashboard commentary. Medium term: open a dialogue
with NCLS Research about a formal data-sharing agreement ahead
of their 2026 wave — the timing is favourable because they are
actively recruiting participant churches now.

---

## 5. Wayback Machine / Common Crawl — historical signal

**What it adds.**

- **Dead-church detection.** If the Wayback Machine's last snapshot
  of `example.org.au` is >12 months old AND the site no longer
  resolves, the church is probably dormant. Today this project has
  no way to distinguish live from zombie entries.
- **Pastor / staff turnover.** Diffing archived `/team`, `/staff`,
  `/about` pages over time gives a rough pastor-tenure series.
- **Sermon cadence history.** Comparing `/sermons` pages at 6-month
  intervals gives a historical cadence proxy for churches that
  started publishing sermons before this project began harvesting.

**Access.**

- **Wayback Machine CDX Server API.** Free. Single HTTP call per
  URL: `https://web.archive.org/cdx/search/cdx?url=example.com&output=json`.
  Returns all known snapshots with timestamps. Snapshot content
  fetched via `https://web.archive.org/web/TIMESTAMP/URL`.
- **Common Crawl CDX index.** Free. Queries
  `https://index.commoncrawl.org/` for snapshot WARC offsets.
  Higher volume, more historical depth, but bulkier to work with.

**Licensing.** Wayback is a non-profit archive; ToS permit research
use and caching of snapshots, but forbid large-scale republishing.
Common Crawl is explicitly released for research use (CC0-
equivalent).

**Current state.** Absent. (The `crawl4ai` library has an internal
Common Crawl index hook, but this project does not invoke it.)

**Effort.** Low. Single scraper calling CDX per church URL in the
`churches` table; write snapshots-summary to a new `site_history`
table (first_seen, last_seen, snapshot_count).

**Recommendation.** Defer to Phase 3. Cheap to build but the
highest-value use (dead-church pruning) matters most once the
database is larger and staler. For now, mark it on the roadmap.

---

## 6. Microsoft AU Building Footprints + OSM building geometry

**What it adds.** Church-building footprint polygons → approximate
floor area → seat-capacity denominator. Useful for normalising
attendance signals ("300 adults on Sunday" means different things
in a 150-seat country church vs. a 2,000-seat megachurch building).

**Access.**

- **Microsoft AU Building Footprints.** GeoJSON, ODbL licence
  (compatible with OSM), frozen snapshot at 2020-06-21. 11.3M
  polygons, 845 MB zipped (~6.4 GB unzipped). Direct download from
  Azure Blob Storage; no API. Polygons only — no height or
  area attribute (compute area from geometry).
- **OSM `building=*` via Overpass API.** Smaller coverage than
  Microsoft but sometimes tags `building=church`, `height`, or
  `capacity`. Already wired in via `discovery/osm.py` for
  `amenity=place_of_worship` nodes; the same Overpass query can
  be extended to pull intersecting buildings.

**Licensing.** Both ODbL — compatible with republishing in a
research database with attribution and share-alike on derivative
geo-data.

**Current state.** Absent for footprints. OSM integration pulls
POI only (`place_of_worship` nodes, not the surrounding building
polygons).

**Effort.** Moderate. One-time 6 GB download + spatial join
(PostGIS or GeoPandas) to match each `churches` row to its nearest
building polygon. Compute area. Store `building_area_m2` column.
Storage for the footprint set itself is the main cost.

**Recommendation.** Medium priority. Only worth building once
another attendance signal (YouTube stats, NCLS aggregate, Sydney
Anglican reporting) is in place to normalise *against*. Nice-to-
have, not transformative on its own.

---

## Suggested sequencing

| # | Source | Blockers? | Engineer-days (rough) |
| - | ------ | --------- | --------------------- |
| 1 | YouTube stats extension | None. Extend `discovery/youtube.py`. | 1 |
| 2 | ACARA school linkage | Download + fuzzy match + new table. | 3-5 |
| 3 | Sydney Anglican stats scraper | One scraper; prove the join. | 2-3 |
| 4 | NCLS public aggregates in dashboard + open dialogue for 2026 data | Non-technical: contact NCLS Research. | 0.5 + lead time |
| 5 | Wayback CDX integration (Phase 3 dead-church pruning) | Defer until later. | 2 |
| 6 | Microsoft AU building footprints (normalisation denominator) | Requires #1-#3 to normalise *against*. | 3-4 |

None of these replaces the core sermon-content pipeline; each is a
complementary signal that lets a dashboard tile move from
"how often do they preach" toward "how many people are listening,
in what kind of building, in what kind of community."
