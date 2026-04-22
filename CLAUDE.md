# CLAUDE.md — Church Data Project

## Language and Locale

- Write all documentation and comments in Australian English (`en-au`).
- Use Australian spelling conventions (e.g. colour, organise, licence).

## Python Environment

- Always use **uv** for package management and virtual environments.
- Use **Python 3** to run all scripts.

## File and Folder Conventions

- Never save files directly under the project root. Check if a suitable folder exists before saving.
- Create intelligently named subfolders as needed (e.g. `tests/`, `scripts/`, `data/`, `docs/`, `src/`).
- Suffix generated output files with a datetime stamp (e.g. `report_2026-04-18T0930.csv`).

### Crawl output layout

Crawl artifacts follow a **raw → processed** split under `data/webs/`:

```
data/webs/
  raw/                             # crawlers write here; pristine, never mutated
    {domain}/
      crawl.json                   # latest run summary (overwrite-on-rerun)
      crawl-history.jsonl          # append-only, one JSON per crawl attempt
      provenance/{YYYY-MM-DDTHHMM}/
        robots.txt, llms.txt, llms-full.txt, sitemap-00.xml
      homepage/
        index.md
        index.html                 # sibling, only when --keep-raw is set
      sermons/
        {slug}.md
        {slug}.html                # sibling, only when --keep-raw
      beliefs/ governance/ staff/ about/
  processed/                       # extractors write here; wipe-and-rebuild
    {domain}/
      extracts.json
      articles.jsonl, links.jsonl
      emails.json, phones.json, socials.json
      podcasts.json, feeds.json, youtube.json
      external_domains.json, navigation.json
      cleaned-markdown/            # nav-stripped mirror of the category tree
```

Domains are www-stripped (`balgowlahanglican.com.au`, not `www.balgowlahanglican.com.au`).
The datetime stamp lives only inside `raw/{domain}/provenance/` and inside each
`crawl-history.jsonl` entry — not in the domain folder name itself. Re-crawls
overwrite the markdown siblings; re-extracts wipe `processed/{domain}/` entirely.
`site_crawls.output_dir` stores the relative path to the raw domain folder.

## Navigation Boundaries

- Never navigate above or outside this project directory (`/mnt/e/CodeProjects/church_data/`). All file operations must stay within this boundary.

## Style

- No emojis in scripts or generated files.

## Changelogs

- Maintain a detailed `changelog.md` in the project root with human-readable entries.
- Maintain a corresponding `changelog.csv` in the project root for machine-readable tracking.
- Update both changelogs whenever meaningful changes are made.

## End-to-end pipeline

Full chain: **crawl → extract → ingest-links → resolve-feeds → ingest-feeds
→ ingest-youtube (→ optional fetch-transcripts)**. Each step has its own
CLI so you can rerun any segment granularly. The umbrella command
`run-pipeline` chains them all via subprocess (fails fast on any non-zero
exit):

```bash
# One shot — crawls 25 likely-church sites and goes all the way to sermons
uv run python -m church_data run-pipeline --limit 25 --fetch-transcripts

# Re-process what's already crawled (no fresh network crawl)
uv run python -m church_data run-pipeline --skip-crawl

# Just the YouTube leg on existing site_links rows
uv run python -m church_data ingest-site-youtube --max-items 100
```

### Step reference

```bash
# 1. Category-targeted crawl (homepage + sermons + beliefs + governance + staff + about)
#    Writes raw markdown + optional HTML siblings to data/webs/raw/{domain}/.
uv run python -m church_data crawl-focused --limit N --keep-raw \
    --name-contains church        # repeatable; filters plan to names/URLs that match
                                  # (OR across tokens). See src/church_data/db.py:
                                  # get_sites_needing_crawl(name_contains=[...]).

# 2. DNS / HTTP reachability probe (writes to data/webs/raw/{domain}/ping/)
uv run python -m church_data probe-dns --limit N

# 3. Post-process — strip nav, extract links/emails/socials, build summary.json
#    Reads .md AND sibling .html (when --keep-raw was used) so footer/nav/
#    iframe links (socials, YouTube, podcast) that crawl4ai's markdown
#    generator strips are still captured. Writes data/webs/processed/{domain}/.
uv run python -m church_data extract-sites

# 4. Catalogue external links per church into the site_links review table
#    (deduped by (domain, kind, target); preserves manual status/notes on re-run).
uv run python -m church_data ingest-site-links

# 5. Resolve site_links targets into real feed URLs
#    - kind=youtube  -> resolve_channel_id -> Atom URL (legacy; see step 6)
#    - kind=podcast  -> iTunes lookup by id -> feedUrl (Apple); Spotify marked unresolvable
#    - kind=rss      -> passed through after false-positive filter (images, validator hosts)
uv run python -m church_data resolve-site-feeds --min-source-count 2

# 6a. Fetch resolved RSS / podcast feeds, parse, upsert into sermons
#     (plus inline bible_references + themes extraction per sermon).
uv run python -m church_data ingest-site-feeds

# 6b. YouTube ingest via yt-dlp channel enumeration.
#     YouTube's /feeds/videos.xml?channel_id=... endpoint now 404s site-wide
#     (confirmed against Rick Beato / NASA / TED). Replaced by yt-dlp
#     extract_flat='in_playlist' over the /videos tab. Sermons use guid
#     prefix 'yt:<video_id>'. Inline date enrichment uses the android
#     player client to bypass YouTube's bot-detection block on the web
#     client; --no-enrich-dates to disable.
uv run python -m church_data ingest-site-youtube --max-items 100

# 7. (Optional) Transcript fetch for YouTube sermons via yt-dlp captions.
#    Currently hits YouTube's 'Sign in to confirm you're not a bot' block
#    for the web player_client — needs cookie auth (deferred).
uv run python -m church_data fetch-transcripts --limit N

# 8. (Maintenance) Backfill sermon_date for already-ingested YouTube
#    sermons where flat enumeration didn't include upload_date.
uv run python -m church_data backfill-youtube-dates --limit N
```

### Key tables produced by the pipeline

| Table | Populated by | Purpose |
|---|---|---|
| `site_crawls` | crawl-focused | Per-domain crawl outcomes (status, error_detail, timing) |
| `site_dns` | probe-dns | A/AAAA/MX/NS/TXT + reachability |
| `site_extracts` | extract-sites | Per-domain counts (pages/links/emails/youtube/etc.) |
| `site_links` | ingest-site-links + resolve-site-feeds + ingest-site-feeds + ingest-site-youtube | Deduped catalogue of outbound YouTube/podcast/RSS URLs per church with resolve + ingest status |
| `sermons` | ingest-site-feeds, ingest-site-youtube | One row per sermon; GUID prefix `yt:` distinguishes YouTube-sourced from podcast-sourced |
| `bible_references`, `themes` | inline during sermon insert | Extracted from title + summary body |
| `sermon_transcripts` | fetch-transcripts | yt-dlp-fetched captions per YouTube sermon |

### site_links review workflow

`site_links.status` has four states: `discovered` (initial), `accepted` /
`rejected` (manual curation), `imported` (downstream ingest ran). The
table is an UPSERT target so re-crawls preserve your curation. Columns
`resolved_feed_url` / `resolve_status` are filled by `resolve-site-feeds`;
`notes` is set by `ingest-site-feeds` / `ingest-site-youtube` with the
per-row outcome (`sermons_added=N dup=M ...`).

### DNS pre-screen (crawl-focused)

`crawl-focused` runs a parallel `socket.getaddrinfo` pre-screen before
launching any browser. NXDOMAIN sites are skipped and recorded in
`site_crawls` as `status='error'`, `error_detail='dns_nxdomain'`. This avoids
~5min of sitemap-discovery retries per dead domain.

- `--skip-dns-prescreen` — escape hatch (run the old behaviour).
- `--dns-prescreen-timeout` — per-host lookup timeout (default 2s).

### Stuck-site manifest

`site_crawls` is the canonical manifest of crawl outcomes. Useful queries:

```sql
-- Sites that timed out or failed in the most recent run
SELECT website, status, error_detail, duration_s
FROM site_crawls
WHERE status = 'error'
ORDER BY last_attempt_at DESC;
```

`error_detail` values include `dns_nxdomain` (pre-screen) and
`site_timeout after Ns` (asyncio cancel of the per-site coroutine).

### Tuning knobs

- `--concurrency` — sites in flight in parallel (semaphore).
- `--per-site-concurrency` — pages per site in parallel
  (crawl4ai `MemoryAdaptiveDispatcher`).
- `--site-timeout` — wall-clock per site; on timeout the site is marked
  error and the slot is freed.
- `--page-timeout` — Playwright per-page navigation timeout (seconds);
  passed through to `CrawlerRunConfig.page_timeout` as ms.
- `--keep-raw` — also save rendered HTML as a sibling to each `.md`.
- `-v` (global) — DEBUG logs. crawl4ai's own `[FETCH]/[SCRAPE]/[COMPLETE]`
  per-page lines are governed by `BrowserConfig(verbose=…)` in
  `src/church_data/crawl/focused.py`.

### Monitoring a long pipeline

Any `run-pipeline` / `crawl-focused` invocation that touches more than a
handful of sites MUST be backgrounded with these three monitors armed so
the user has visible progress without polling. Tee stdout to a
session-known log path (e.g. `/tmp/pipeline-100.log`) first — every
monitor below reads from that file or from the live DB.

| Monitor | Script | Cadence | What it tells you |
|---|---|---|---|
| **Heartbeat** | `scripts/crawl-heartbeat.sh LOG TARGET 8` | every 60s | Last 8 active sites with per-site page progress and per-category breakdown. Best for "is the crawl alive". |
| **DB rollup** | `scripts/pipeline-rollup.sh 120` | every 120s | Live DB totals: crawl success/partial/error counts, `site_links` rows added, resolve outcomes by kind, sermons added, top-3 churches by sermons. Best for "what has actually landed". |
| **Per-site report** | `python scripts/pipeline-per-site.py LOG` | bursts at end-of-crawl (the CLI emits the per-site `site=... status=...` summary in a post-loop batch, not incrementally) | One line per site with church name, host, pages, categories, duration, error. Best for the post-mortem. |

Also arm a **phase-transition monitor** separately so each `===== [label] $ ...` boundary between `crawl / extract / ingest-links / resolve-feeds / ingest-feeds / ingest-youtube` is announced:

```bash
tail -F LOG | grep -E --line-buffered \
  "^=====|^extracted=|^ingested|^resolved ok=|^feeds:|^sermons:|^channels:|pipeline complete|failed with exit|Traceback"
```

Keep error-filter `grep` alternations tight so `-v` DEBUG `httpcore` noise
(e.g. a bare `TimeoutError` inside an httpcore log line) doesn't fire as
a false positive. Good filter: `focused site=|site_timeout|dns_nxdomain|Traceback|CRITICAL|church_data.*ERROR` —
scoping `ERROR` to the `church_data.*` logger only.

## Power BI Model

The semantic model for `reports/church_data.pbix` is authored as TMDL at
`powerbi/tmdl/` (source of truth). Deploy and refresh are driven from
Windows-native PowerShell (not WSL), since ADOMD/TOM and Tabular Editor are
Windows-only.

### Tools

- **Tabular Editor 2** — installed at `D:\Program Files (x86)\Tabular Editor\`.
  Deploys TMDL to the live Power BI Desktop instance via CLI.
- **TOM / AMO** — DLLs bundled with Tabular Editor are reused for direct model
  operations (metadata-only changes, TMSL refresh).
- **Power BI Modeling MCP** — run from Windows via WSL interop (see the
  user-level memory `powerbi_mcp_wsl_trick.md`). Useful for reads
  (`ListConnections`, `GetStats`, `List` tables). MCP writes currently hit
  confirmation friction; prefer the PowerShell scripts below for writes.

### Deploy workflow

The `.pbix` must be open in Power BI Desktop. Port and database GUID are
auto-detected.

```powershell
# from Windows PowerShell, or via WSL interop
powershell.exe -ExecutionPolicy Bypass -File scripts\deploy-model.ps1          # deploy only
powershell.exe -ExecutionPolicy Bypass -File scripts\deploy-model.ps1 -Refresh # deploy then full refresh
powershell.exe -ExecutionPolicy Bypass -File scripts\deploy-model.ps1 -RefreshOnly # refresh only
```

### Metadata-only operations

When changing only measures / display folders / calculated tables (i.e. no
partition work), use direct TOM scripts to avoid triggering a full data
re-validation:

```powershell
powershell.exe -ExecutionPolicy Bypass -File scripts\reorganise-measures.ps1
```

All reporting measures live in the `_Measures` table. Display folders are
prefixed with a domain tag (e.g. `Sermons\Counts`, `Bible\Testament Split`)
for discoverability in the field list.

### First-time credential setup

Power BI Desktop needs ODBC credentials saved once for the SQLite partition
source. In Desktop: Home -> Transform data -> **Data source settings** ->
select the `Odbc ... church_data.db` row -> **Edit Permissions** -> choose
`Default or Custom` (or `Basic` with blank user/pass) -> Save. After this,
script-driven refreshes run without prompting.

### Known gotchas

- **PublishedAt timezone suffix.** `sermons.published_at` in SQLite stores
  ISO8601 with `+00:00`. Tabular `dateTime` cannot parse it. The Sermons
  partition M strips the suffix via `substr(published_at, 1, 19)`. Any new
  datetime-typed column sourced from SQLite must apply the same pattern
  unless the value is already naive.
- **TE2 CLI `-O` re-validation.** Deploying with overwrite triggers a
  schema-vs-data re-validation on retained partitions. Large measure/
  metadata refactors on a populated model are safer via a direct TOM script
  (see `reorganise-measures.ps1`) than a TMDL redeploy.
- **Stale `msmdsrv.port.txt`.** Detection in `deploy-model.ps1` uses
  `netstat` against the live `msmdsrv.exe` PID rather than the port file,
  which can be stale from previous Desktop sessions.
