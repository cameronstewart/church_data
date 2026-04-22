# Changelog

All notable changes to the Church Data project are documented here.

## 2026-04-22 (pipeline: per-site errors no longer fatal + YouTube kind split)

### Fixed
- `crawl-focused` and `extract-sites` were returning exit code 2 if any per-site/per-domain error occurred (timeouts, anti-bot blocks, 4xx, malformed HTML). `run-pipeline` treats non-zero exits as fatal, so a batch of 100 sites with 2 timeouts aborted the entire chain before extract / ingest could run. Per-site errors are routine and must not poison the pipeline — both commands now return 0 for site-level errors and reserve exit 1/2 for catastrophic failures (missing dependency, DB unavailable) which are already handled earlier via explicit returns.
- `ingest-site-feeds` was happily fetching every `resolved_feed_url` including YouTube Atom URLs (which all 404 since YouTube deprecated `/feeds/videos.xml`), then marking those rows `status='imported'`. `ingest-site-youtube` then skipped them via its `status != 'imported'` filter — 189 resolved YouTube channels sat orphaned after Phase A of a run. Fix: `ingest-site-feeds` now excludes `kind='youtube'` by default (still targetable via explicit `--kind youtube` if YouTube ever restores the endpoint). Rescue UPDATE on the 189 orphaned rows: `UPDATE site_links SET status='discovered', notes=NULL WHERE kind='youtube' AND status='imported' AND notes LIKE 'fetch_error%'`.

## 2026-04-22 (full pipeline: crawl → extract → feed-resolve → sermons)

### Added
- **End-to-end `run-pipeline` CLI** — chains `crawl-focused` → `extract-sites` → `ingest-site-links` → `resolve-site-feeds` → `ingest-site-feeds` → `ingest-site-youtube` (→ optional `fetch-transcripts`) as subprocesses. Fails fast on any non-zero exit. `--skip-crawl` for re-processing previously crawled data. `--skip-youtube` / `--fetch-transcripts` flags for the terminal steps. Each step retains its own CLI for granular reruns.
- **`resolve-site-feeds` CLI** — walks `site_links` and resolves each kind into an actual feed URL: YouTube via `resolve_channel_id` → Atom URL, Apple Podcasts via iTunes `/lookup?id=N` → `feedUrl`, Spotify marked unresolvable (no public RSS), RSS passed through after false-positive filter. Adds 4 columns to `site_links`: `resolved_feed_url`, `resolved_at`, `resolve_status`, `resolve_error`.
- **`ingest-site-feeds` CLI** — fetches every resolved feed, parses via `rss.parse_feed_source`, and upserts into `sermons` (plus inline `bible_references` + `themes` extraction). Tags each `site_links` row `status='imported'` with a note (`sermons_added=N dup=M` or error detail).
- **`ingest-site-youtube` CLI** — enumerates videos on each YouTube channel via yt-dlp (`extract_flat='in_playlist'`, no video download) and upserts one sermon per video. Replaces the dead `/feeds/videos.xml` Atom path. GUID prefix `yt:<video_id>` keeps YouTube sermons distinct from podcast ones.
- New module `ingest/youtube_channel.py` — `enumerate_channel_videos(url, max_items)` + `video_to_sermon_row(v, church_id)` helpers.

### Fixed
- **YouTube's `/feeds/videos.xml` Atom endpoint is dead.** Confirmed against major non-church channels (Rick Beato, NASA, TED) — 404 everywhere. Resolve step still records the intended Atom URL for reference, but ingest-site-feeds is no longer the right tool for YouTube; `ingest-site-youtube` is.
- **RSS classifier false-positives.** `post_process.classify_link_kind` was treating `rss.png` (image file) and `validator.w3.org/feed/check.cgi` as RSS feeds because both contain `/rss` or `/feed`. Added two guards: image-extension denylist (`.png`/`.jpg`/`.jpeg`/`.gif`/`.webp`/`.svg`/`.ico`/`.css`/`.js`) and non-feed host denylist (`validator.w3.org`, `feedvalidator.org`). gracepoint's feeds.json dropped from 3 → 1 (the real sermons feed).

### Ingest results (first end-to-end run across 30 domains)
- `sermons` +563 rows (date range 2018-05-27 → 2026-04-14), driven entirely by 4 podcast feeds: C3 Currumbin (284), Trinity Para Hills (151), Village Church Tasmania (100), Belong Melbourne (28).
- `sermons` +60 more from yt-dlp channel enumeration (inchurch.com.au + nnsw.adventist.org.au at 30 videos each).
- `bible_references` +269, `themes` +425 (extracted inline per sermon).

### Known limitations / follow-ups
- **YouTube transcript fetch hits bot-detection.** yt-dlp's web-client `extract_info` (used by `fetch-transcripts` for per-video captions) triggers YouTube's "Sign in to confirm you're not a bot" block. The android player client bypasses this for metadata (see next bullet), but captions still require either cookies or a different extractor path — deferred.
- Spotify podcast URLs are unresolvable (no public RSS). When a church has both Apple + Spotify, we use the Apple feed; Spotify-only churches are skipped.

### Date enrichment for YouTube sermons
- Flat channel enumeration (`extract_flat='in_playlist'`) doesn't return `upload_date`, so every YouTube sermon landed with `sermon_date=NULL`.
- Fix: `fetch_video_metadata()` in `ingest/youtube_channel.py` uses `extractor_args={'youtube': {'player_client': ['android']}}` — the only client that currently bypasses the bot block without cookie auth.
- `ingest-site-youtube` now enriches dates inline for every newly-inserted sermon (enabled by default; `--no-enrich-dates` to skip). ~1-2s per video.
- New `backfill-youtube-dates` CLI for existing NULL-date rows. First backfill on the 60 pre-existing YouTube sermons: all 5 smoke-test samples filled `2025-04-03`.

## 2026-04-22 (site_links catalogue + HTML-aware extractor)

### Added
- New `site_links` table — one row per `(domain, kind, target)`; stores discovered YouTube / podcast / RSS URLs per church with `source_count`, `status` (`discovered|accepted|rejected|imported`), and `notes`. UPSERT preserves status across re-extracts so curation effort isn't lost.
- `church-data ingest-site-links` — reads `data/webs/processed/{domain}/{youtube,podcasts,feeds}.json` and upserts into `site_links`. `--domain`, `--root`, `--verbose` flags.
- `extract.extract_links_html(html, page_url)` — BeautifulSoup-based link extractor for raw HTML siblings; picks up `<a href>`, `<iframe src>`, plus bare URLs/emails in text.
- `post_process.extract_domain` now merges HTML-sourced links with markdown-sourced ones when the `.html` sibling exists (from `crawl-focused --keep-raw`). Dedup by `(scheme, target)` per page.
- `db.upsert_site_link()` and `db.count_site_links()` helpers.

### Why
- crawl4ai's markdown generator strips anchors in footer / nav / iframe contexts — exactly where YouTube / podcast / social links live on themed Squarespace + Wix sites. Markdown-only extraction found **3 feed candidates across 66 domains**; HTML-aware extraction found **253** (YouTube 218, podcast 32, RSS 3). Deduping into `site_links` yielded **112 distinct URLs across 30 churches**.
- A queryable table with a `status` column is the right handoff between automated discovery and manual curation — we can now promote accepted rows into the canonical feeds / channels pipeline without re-crawling.

### Known follow-ups
- RSS classifier false-positives (hits `rss.png` image and `validator.w3.org/feed/check.cgi`). Tighten `_RSS_PATH_HINTS` to exclude image extensions and known non-feed hosts.

## 2026-04-22 (crawl-focused --name-contains filter)

### Added
- `crawl-focused --name-contains TOKEN` — repeatable flag that restricts the crawl plan to churches whose `name` OR `website` contains TOKEN (case-insensitive). OR across tokens, so `--name-contains church --name-contains parish` matches either.
- `db.get_sites_needing_crawl()` grew a `name_contains: list[str] | None` parameter that emits `LOWER(c.name) LIKE ? OR LOWER(c.website) LIKE ?` per token, joined by OR.

### Why
- A `--limit N` sweep of the full church list picks up a long tail of obviously-not-church organisations (schools, insurance firms, mosques, Buddhist temples) because they sit in the `churches` table from broad seeds. Filtering by name/url lets a trial run focus on sites that are very likely to be churches without having to manually curate the seed list first.

## 2026-04-22 (raw/processed split under data/webs/)

### Changed
- Crawl and extract output are now split into two sibling trees:
  - `data/webs/raw/{domain}/` — crawlers write here; pristine, never mutated.
  - `data/webs/processed/{domain}/` — extractors write here; wipe-and-rebuild on every run.
- `crawl-sites` and `crawl-focused` default `--out` moved from `data/webs/` to `data/webs/raw/`.
- `extract-sites` now takes both `--root` (default `data/webs/raw/`) and `--out` (default `data/webs/processed/`). The former `extracts/` subfolder inside each raw domain is gone; all derived JSON/JSONL + cleaned-markdown now land under the parallel processed tree.
- `crawl/post_process.py:extract_domain(domain_dir, *, out_dir=...)` accepts an explicit `out_dir`; defaults to `domain_dir.parent.parent / "processed"` so the raw→processed mapping works without configuration.
- Existing content was migrated: `data/webs/cch.net.au/` moved to `data/webs/raw/cch.net.au/`; legacy `data/webs/raw/crawls/` and `data/webs/raw/ping/` from earlier experiments left in place.
- CLAUDE.md "Crawl output layout" rewritten to document the raw/processed split.

### Why
- Separate raw from derived so re-extract is obvious (wipe all of `processed/{domain}/`) and gitignore patterns are clean (raw is the primary source of truth, processed is recomputable).
- Multiple processing pipelines can now coexist as siblings under `processed/` (future: `sermons/`, `topics/`, etc.) without polluting the raw crawl folder.

---

## 2026-04-22 (extract-sites post-processing pipeline)

### Added
- `church-data extract-sites` CLI — post-processes each `data/webs/{domain}/` folder into an `extracts/` subfolder. Raw crawl output stays pristine.
- `crawl/post_process.py` — new module with:
  - `classify_link_kind()` — youtube / podcast / social / rss / pdf / email / phone / web, works on both absolute and relative URLs.
  - `strip_navigation()` — drops leading bare-link blocks (the Squarespace/Wix/theme-heavy WordPress pattern where nav has no explicit heading) plus any mid-document `## Main Menu` / `## Navigation` heading.
  - `extract_domain()` — orchestrator; wipes + rebuilds `extracts/` so reruns are idempotent.
  - `upsert_extract()` — writes the new `site_extracts` DB row.
- `site_extracts` SQLite table keyed on `website`: per-domain counts of pages, words, internal/external links, emails, phones, socials, YouTube links, podcast links, RSS links, PDFs, nav items.
- Per-domain output under `data/webs/{domain}/extracts/`:
  - `extracts.json` — summary mirroring the DB row plus `kind_counts`.
  - `articles.jsonl`, `links.jsonl` — line-per-record inventories.
  - `emails.json`, `phones.json`, `socials.json`, `podcasts.json`, `feeds.json`, `youtube.json`, `external_domains.json`, `navigation.json`.
  - `cleaned-markdown/` — nav-stripped mirror of the category tree, suitable for word-count / topic analysis.
- `tests/test_post_process.py` — 11 tests covering the classifier (absolute + relative-path + YouTube/Podbean/Anchor/Subsplash/Facebook/Instagram/PDF/RSS hints), nav stripping, end-to-end extract of a fake 3-page domain, idempotent rerun, DB upsert round-trip.

### Design
- Raw `.md` + `.html` siblings under the category folders are **never mutated**. All derived artifacts live under `extracts/`. Re-extract can happen any time with different rules, no re-crawl needed.
- Link extraction runs against raw markdown (so nav links stay in the inventory — they're the main source of "this site has a YouTube channel / Facebook page" signal). Article / word-count analysis runs against the nav-stripped body.
- 253 tests passing.

---

## 2026-04-21 (YouTube transcript backfill via yt-dlp)

### Added
- **`church-data fetch-transcripts` CLI subcommand** — downloads
  captions for every sermon whose `source_link` or `audio_url` is a
  YouTube watch URL, using yt-dlp in subtitle-only mode
  (`skip_download=True`, `writesubtitles=True`,
  `writeautomaticsub=True`). No video is downloaded. Prefers manually
  uploaded subs over auto-generated, and English variants
  (`en-AU`, `en-GB`, `en-US`, `en`) over other languages. Flags:
  `--church-id`, `--limit`, `--force` (re-fetch even if a row already
  exists), `--sleep` (seconds between calls, default 1.0; throttles
  the YouTube timedtext endpoint), `--dry-run`.
- **`sermon_transcripts` SQLite table** — one row per sermon,
  `UNIQUE(sermon_id)` so `--force` re-runs UPSERT over the existing
  row. Columns: `sermon_id` (FK to `sermons`), `video_id`, `language`,
  `source` (`yt-dlp-manual` | `yt-dlp-auto`), `status`
  (`success` | `no_captions` | `unavailable` | `error`), `text`
  (one line per cue), `segments_json` (JSON list of
  `{start, end, text}`), `error_detail`, `fetched_at`. Indexes on
  `status` and `video_id`. The non-success statuses let a bulk
  backfill skip already-attempted sermons without retrying every run.
- **`ingest/youtube_transcript.py` module** — `extract_video_id()`
  (handles `watch?v=`, `youtu.be/`, `/embed/`, `/v/`, `/shorts/`,
  `/live/` across main and nocookie hosts), `parse_srt()` and
  `parse_vtt()` (minimal in-repo parsers; avoids a new dependency),
  `_pick_subtitle_file()` (ranks yt-dlp's output by
  manual-over-auto and language preference), and `fetch_transcript()`
  returning a `TranscriptResult` dataclass. Catches yt-dlp
  `DownloadError`/`ExtractorError` and classifies "video unavailable"
  / "private" / "removed" messages as `unavailable` vs unexpected
  `error`.
- **`db.py` helpers** — `get_sermons_needing_transcripts()` plans the
  backfill (YouTube-linked sermons with no transcript row, ordered
  newest-first) and `upsert_sermon_transcript()` handles the
  `ON CONFLICT(sermon_id) DO UPDATE` path so `--force` re-runs
  refresh the existing row rather than inserting duplicates.
- **`yt-dlp>=2025.1.15` pinned in `pyproject.toml`** — pulled into
  the base dependency set so `uv sync` installs it automatically.

### Notes
- **Why yt-dlp rather than the official API.** The YouTube Data
  API v3 `captions.download` endpoint requires OAuth and only works
  for videos the authenticated user owns; it cannot retrieve
  third-party channel transcripts. yt-dlp scrapes the same public
  `timedtext` endpoint the YouTube web player uses, which is
  accessible without auth.
- **Why yt-dlp rather than `youtube-transcript-api`.** yt-dlp is
  more resilient to YouTube's periodic endpoint changes (well-
  maintained, ships frequent releases) and already handles the
  `en.*` wildcard expansion for locale variants. Subtitle-only mode
  writes `.srt` / `.vtt` files to a per-batch tmp dir which is
  cleaned up on exit.
- **Rate limiting.** The default 1.0 s sleep between videos is
  conservative; on a short backfill you can drop it. If YouTube
  starts returning 429s, raise `--sleep` rather than adding a
  retry loop so the rate hit is obvious in the logs.

## 2026-04-21 (Crawl output naming cleanup — `data/webs/{domain}/`)

### Changed
- `crawl-sites` and `crawl-focused` both now write into `data/webs/{domain}/` — one stable folder per domain, no datetime suffix in the folder name. Re-crawls overwrite the markdown siblings (most recent wins).
- `crawl.json` replaces `_meta.json` as the latest-run summary (first-class artifact, no underscore prefix).
- New `crawl-history.jsonl` per domain — append-only log, one JSON line per crawl attempt. That's where "when did we last crawl this?" answers come from, not folder names.
- `provenance/{YYYY-MM-DDTHHMM}/` replaces `_raw/` as the home for `robots.txt`, `llms.txt`, `llms-full.txt`, `sitemap-NN.xml`. Bucketed per crawl run so upstream changes are auditable.
- Raw HTML (when `--keep-raw` is passed) is now a sibling of its `.md` (e.g. `sermons/listen-1.md` + `sermons/listen-1.html`) instead of living in a parallel `_raw/pages/{category}/` tree. Diff / audit is trivial.
- Domain slug strips `www.` for cleaner paths — `balgowlahanglican.com.au`, not `www.balgowlahanglican.com.au`. CNAME / host fingerprints are captured in `site_dns` if needed.
- `url_to_filename("https://site/")` returns `"index"` (was `"homepage"`) so `keep_raw` sibling becomes `index.html` — matches static-site tooling.
- CLAUDE.md now has a "Crawl output layout" section pinning the structure.

### Files touched
- `src/church_data/crawl/focused.py` — `domain_slug()`, `run_dir = out_dir / domain`, `provenance/{stamp}/` path, `crawl.json`, `crawl-history.jsonl`, raw-HTML sibling, special-case `index.md/html` for the homepage category.
- `src/church_data/crawl/site.py` — matching domain-slug + `run_dir = out_dir / domain` for `crawl-sites`.
- `src/church_data/cli.py` — unified `--out` default (`data/webs`) across both crawl commands; `--keep-raw` help text updated.
- `CLAUDE.md` — new Conventions subsection.
- `tests/test_site_crawler.py`, `tests/test_focused_crawl.py` — updated expectations; added `domain_slug` tests.

### Not yet done
- One-shot shell migration of existing `data/crawled/*_YYYY-MM-DD/` and `data/webs/focused/*_YYYY-MM-DDTHHMM/` folders into the new `data/webs/{domain}/` shape. Trivial to write when needed; new crawls use the new layout immediately.

---

## 2026-04-21 (YouTube engagement stats via Data API v3)

### Added
- **`church-data yt-stats` CLI subcommand** — refreshes channel
  statistics (subscriber / view / video counts) for every church whose
  `rss_feed_url` is a YouTube Atom feed. Calls YouTube Data API v3
  `channels.list?part=snippet,statistics` in batches of 50 IDs per
  call (1 quota unit per call; free daily quota 10,000 units is more
  than enough for a full AU refresh). Flags: `--limit`,
  `--since-hours` (default 24), `--channel-id`, `--church-id`,
  `--dry-run`.
- **`youtube_channel_stats` SQLite table** — time-series: one row per
  `(channel_id, fetched_at)` so growth over time is queryable. Fields:
  `channel_id`, `church_id` (FK to `churches`), `title`, `description`,
  `custom_url`, `country`, `published_at`, `subscriber_count`,
  `view_count`, `video_count`, `hidden_subscriber_count`, `fetched_at`.
  Indexes on `channel_id`, `church_id`, `fetched_at`.
- **`discovery/youtube.py` additions** — `ChannelStats` dataclass plus
  `channel_id_from_feed_url()`, `fetch_channel_stats()`, and
  `_parse_channel_item()`. Batching, dedup, hidden-subscriber handling,
  and graceful degradation on HTTP errors (logged, not raised).
- **`db.py` helpers** — `get_youtube_channels_for_stats()` plans the
  refresh (selects never-fetched + stale-past-window, oldest-first) and
  `insert_youtube_channel_stats()` persists each snapshot. Time-series
  insert is `INSERT OR IGNORE` on the `(channel_id, fetched_at)` UNIQUE
  so a same-second re-run is a safe no-op.
- **`config.YOUTUBE_API_KEY`** — read from `YOUTUBE_API_KEY` or
  `CHURCH_DATA_YOUTUBE_API_KEY` env vars. Unset by default; the command
  exits cleanly with an instructive error if the user runs it without
  a key configured.
- **19 new tests in `tests/test_youtube_stats.py`** — covering feed-URL
  parsing, response parsing (including hidden-subscriber edge case),
  batching at 50 IDs, input deduplication, non-UC-id skipping,
  error-handling paths (transport errors, HTTP 4xx), missing-API-key
  guard, and the DB round-trip (table creation, insert, plan-selection
  for stale / never-fetched / non-YT rows).

### Notes
- **Free-tier quota math.** `channels.list` costs 1 quota unit per call
  regardless of batch size up to 50. AU churches with a YouTube feed
  number in the low thousands, so a single daily cron can refresh every
  channel at a cost of ~50-100 units/day — far below the 10,000-unit
  free daily cap.
- **Time-series by design.** Storing one row per fetch (not overwriting
  a single latest-stats row) lets the dashboard plot subscriber /
  view / video-count trajectories and compute growth velocity. A
  latest-only query uses the same table with
  `WHERE fetched_at = (SELECT MAX(fetched_at) FROM youtube_channel_stats
  WHERE channel_id = ?)`.
- **Hidden subscriber handling.** YouTube returns
  `hiddenSubscriberCount: true` with no `subscriberCount` field for
  small or opted-out channels. The table stores `subscriber_count =
  NULL` in that case so "hidden" and "zero" remain distinguishable
  downstream.
- **Out of scope for this PR.** Dashboard tiles, cron scheduling, and
  backfill of per-video view counts (`videos.list` with the recent
  uploads playlist) are deferred — the foundational stats table and
  refresh loop land first.

## 2026-04-21 (External data-source candidates for engagement signal)

### Added
- **`docs/data-sources-candidates.md`** — per-source assessment of
  six candidate external data sources for attendance / engagement /
  activity signal: (1) YouTube Data API engagement stats extending
  the existing `discovery/youtube.py` module, (2) ACARA My School
  enrolment data for affiliated-school linkage, (3) denomination-
  published statistics (Sydney Anglican, Catholic Directory,
  Uniting, Baptist, PCA), (4) NCLS (National Church Life Survey)
  public aggregates and the path to licensed micro-data, (5)
  Wayback Machine / Common Crawl for dead-church detection and
  historical staff diffs, (6) Microsoft AU Building Footprints for
  seat-capacity denominators. Each entry covers access mechanism,
  licensing, current state in the repo, effort estimate, and
  recommended sequencing.

### Notes
- Ranking (highest fit first): YouTube stats > ACARA > Sydney
  Anglican scraper > NCLS public aggregates > Wayback CDX > MS
  Building Footprints. The first two are the only free-and-unique
  signals with no licensing blockers and low engineering cost.
- NCLS participant / micro-data access requires a formal research
  agreement with NCLS Research; timing is favourable because the
  2026 wave is recruiting now.
- `data/ncls.org.au_domains_2026-04-20/` contains DNS / subdomain
  recon only, not survey data. No licensing relationship established.

## 2026-04-21 (Pew "Digital Pulpit" methodology review)

### Added
- **`docs/pew-methodology-review.md`** — insights memo summarising the
  Pew Research Center 2021 "Digital Pulpit" sermon-analysis
  methodology, with a pipeline-by-pipeline comparison against this
  project (Google Places / InfoGroup / AWS Transcribe / DistilBERT
  vs. OSM / ACNC / local Whisper / Phase 2 TBD), the ideas worth
  borrowing (stratified sampling, per-stage labelled holdouts,
  DistilBERT topic classifier, explicit bias statement), and the
  deliberate divergences (AU has no InfoGroup equivalent; Pew's
  Historically Black Protestant stratum has no AU analog; AU
  Anglicanism splits Evangelical/Mainline at the diocese level, not
  the denomination level).
- **`data/seeds/denomination_traditions.yml`** — maps every unique
  denomination string appearing in `denominations.yml` and
  `feeds.yml` (60 labels) to a closed set of 17 AU-adapted
  traditions (Catholic, Eastern Catholic, Orthodox, Anglican,
  Evangelical Anglican, Mainline Protestant, Evangelical Reformed,
  Baptist, Pentecostal, Migrant Pentecostal, Migrant Protestant,
  Restorationist, Adventist, Holiness, Anabaptist, Non-denominational
  / Independent, Unclassifiable). Includes a `(denomination,
  diocese)` overrides block that reassigns Sydney Anglican to
  Evangelical Anglican. Intended consumers: dashboard aggregation,
  stratified sampling for Phase 2, and triage of crawler-sourced
  labels that fall outside the map.
- **`docs/phase-2-methodology-checklist.md`** — decision log the
  team can tick through before Phase 2 implementation begins. Eight
  sections: sampling strategy, transcription, sermon-validity
  filtering, church-to-register matching, topic classification,
  validation and reporting, bias acknowledgement, and kick-off
  gating. Each item cites the Pew precedent and the recommended AU
  choice.

### Notes
- **No schema or existing-seed changes.** The tradition map is a new
  lookup file alongside `denominations.yml`; the existing seed and
  the directory crawler are untouched. Wiring a `tradition` column
  onto the `churches` table is a follow-up item, deliberately out of
  scope for this review.
- **Coverage.** Every denomination value currently appearing in the
  two seed files resolves to a non-`Unclassifiable` tradition. New
  labels surfaced by the crawler will fall through to
  `Unclassifiable` and must be triaged.

## 2026-04-21 (Dashboard "Trends" tab + AIS loader fixes)

### Added
- **New "Trends" tab** in `src/church_data/dashboard/app.py`, positioned
  between Demographics and Denominations. Surfaces the 2013-2023 ACNC
  AIS backfill as six visualisations with denomination and state
  slicers. Charts: (1) number of religious charities lodging an AIS
  per year; (2) total gross income trajectory in AUD billions; (3)
  income composition as a stacked area of donations/government
  grants/other; (4) charity size mix as a 100% stacked bar using the
  ACNC Small/Medium/Large/Extra Large tiers; (5) paid staff
  (full-time/part-time/casual) alongside (6) volunteers as separate
  panels because volunteers outnumber paid staff ~10x. KPI band at
  top shows latest-year totals with YoY deltas.
- **`load_ais_trends()`** loader that inner-joins `acnc_ais` to
  `churches` on ABN and LEFT JOINs `v_church_denomination` to pick up
  the inferred denomination for ~36% of religious charities (54,512
  of 151,715 charity-year rows). Without the view join, only 33 rows
  had a denomination populated.
- **`_normalise_charity_size()`** helper collapses 'SMALL'/'Small',
  'Extra Large' (FY2022+) into a canonical ordered enum so cross-year
  100%-stacked bars render consistently.

### Fixed
- **Government grants column alias broken for 2017-2023.** The AIS
  CSV header renamed "Government_grants" to "revenue from government"
  in FY2017 but the loader's `_GOVT_GRANTS_COLS` tuple only listed
  the older variants, so every row from 2017 onwards silently wrote
  NULL into `acnc_ais.government_grants`. Added
  `revenue_from_government` to the alias tuple in
  `discovery/acnc_ais.py` and re-ran `import-ais --religious-only`
  for 2017-2023 (all 100,440 affected rows updated in place). The
  JobKeeper spike now shows cleanly: $9.5B (2020) -> $12.8B (2021).
- **Three rogue staff cells in source data** nulled by targeted
  UPDATE:
  - ABN 90809676898 / 2015 / `staff_volunteers` = 2,222,222,222
    (keyboard-repeat; actual volunteer count unknown).
  - ABN 16913115165 / 2020 / `staff_part_time` = 5,104,130
    (looks like a dollar value typed into a headcount field).
  - ABN 95600229475 / 2023 / `staff_full_time` = 3,935,733 (same
    pattern; charity reports $201k gross income).
  Without the nulls, 2023 aggregate FT staff summed to 4M (vs the
  plausible 70k). The loader should grow a sanity-cap on staff
  columns, but that's out of scope for this change — the three known
  bad cells are fixed by UPDATE in-place.

## 2026-04-21 (ACNC AIS historical backfill, 2013-2022)

### Added
- **`scripts/fetch_acnc_ais.py`** — downloader that pulls each year's
  AIS dataset from data.gov.au into `data/acnc/`. Prefers CSV where
  available (2019+); falls back to XLSX and converts the first
  worksheet to CSV via openpyxl for 2013-2018 where only XLSX is
  published. Uses `curl --retry` to ride out data.gov.au's occasional
  read-stalls. Idempotent: existing files are skipped unless
  `--force` is passed. CKAN resource URLs captured from
  `package_show` on 2026-04-21 and baked into the script.
- **Ten additional AIS years** loaded via `import-ais --religious-only`
  (2013-2022), bringing the `acnc_ais` table from 15,596 rows (2023
  only) to 151,715 rows across eleven reporting years. Per year:
  2013=12,142 | 2014=12,393 | 2015=12,686 | 2016=13,024 | 2017=13,431 |
  2018=13,726 | 2019=14,083 | 2020=14,430 | 2021=14,893 | 2022=15,311 |
  2023=15,596. Religious-charity coverage grows ~3,500 rows across the
  decade as new churches register with the ACNC.
- **Three additional program years** (2020-2022) loaded via
  `import-ais-programs`, taking `acnc_ais_programs` from 24,600 rows
  (2023 only) to 88,299 across four years. Programs companion CSVs
  only exist from 2020 onward — the earlier AIS schema had no
  per-program rows.

### Notes
- **2013 has no financial data.** The 2013 AIS schema predates the
  phased-in financial reporting introduced by the ACNC for FY2014
  onward, so `total_gross_income`, `total_revenue`, `total_expenses`,
  etc. are all NULL for 2013 rows. Org metadata (charity size,
  operating states, main activity) is populated. Downstream analytics
  should filter `ais_year >= 2014` when aggregating dollars.
- **Total religious-charity gross income trajectory** (sum across
  loaded rows): $11.8B (2014) -> $26.6B (2023), roughly 2.26x in a
  decade. Sharp jump 2020->2021 ($17.8B -> $22.2B) reflects
  JobKeeper/COVID-era government grants flowing through.
- **XLSX-to-CSV conversion is lossy-safe.** The ACNC XLSX exports
  contain only one worksheet per file; the script copies it verbatim
  with None cells rendered as empty strings. Numeric values retain
  full precision because `data_only=True` resolves formulae but keeps
  raw floats.

## 2026-04-21 (Tier 1 biblical datasets: cross-refs, RCL, ISBE)

### Added
- **Four new SQLite tables** in `db.py` for external biblical reference
  data, keyed by book/chapter/verse so the per-sermon `bible_references`
  table can join to them:
  - `bible_cross_refs` — OpenBible.info verse-to-verse cross-references
    (composite primary key on from+to coordinates, indexed both
    directions and on vote count).
  - `rcl_readings` — Revised Common Lectionary readings with
    `UNIQUE(cycle_year, liturgical_date, reading_order)` so re-imports
    converge.
  - `isbe_entries` + `isbe_entry_refs` — ISBE 1915 encyclopedia entries
    with per-entry passage bags. Entries are unique by headword; refs
    are unique per (entry, book, chapter, verses) via a UNIQUE INDEX
    using COALESCE so NULL-verse rows dedup sanely.
- **Three new CLI subcommands** in `cli.py`:
  - `church-data load-cross-refs [--path PATH] [--refresh] [--dry-run]`
  - `church-data load-rcl --cycle {A,B,C} [--path PATH] [--year YYYY-YY] [--dry-run]`
  - `church-data load-isbe [--path PATH] [--refresh] [--limit-fetch N] [--dry-run]`
- **`src/church_data/discovery/cross_refs.py`** — OpenBible loader.
  Parses the scrollmapper/bible_databases 2025 mirror tab-delimited
  file (OSIS-ish refs like `Gen.1.1`, ranges `Prov.8.22-Prov.8.30`),
  canonicalises via `extract.bible.osis_to_book`, bulk-inserts in 5k
  batches with `ON CONFLICT DO UPDATE`. 344,799 rows loaded on first
  run (1 row — a malformed comment continuation — correctly skipped).
- **`src/church_data/discovery/rcl.py`** — Vanderbilt RCL loader.
  Readings only; Art URLs and Collect prayer text are dropped. Each
  cell parsed via `extract.bible` so `book`/`chapter`/`verse_start`/
  `verse_end` populate alongside the raw citation. Downloader rejects
  HTML responses (Vanderbilt blocks automated CSV downloads — user must
  supply via `--path`).
- **`src/church_data/discovery/isbe.py`** — ISBE loader targeting
  `internationalstandardbible.com` (public domain, stable
  `/LETTER/slug.html` URL structure). Resume-aware fetcher walks the
  26 letter indexes, discovers per-entry URLs via a regex, and caches
  each HTML file on disk. Parser treats one-`<h1>` pages as single
  entries (real ISBE pages) and multi-heading pages as multi-entry
  (fixtures). Body cleaned of nav/script/sidebar chrome; scripture
  refs deduplicated before write.
- **`OSIS_TO_BOOK` dict and `osis_to_book()` helper** in
  `extract/bible.py` — full 66-book coverage for `Gen`, `1Cor`, `Ps`,
  `Matt`, etc. Case-tolerant on the first letter.
- **ISBE short-abbreviation preprocessor** in `extract/bible.py`.
  `_ISBE_SHORT_ABBREV` expands two-letter forms (`Ex`, `Le`, `Nu`,
  `De`, `Ru`, `Ge`, `Mt`, `Mk`, `Lk`, `Jn` etc.) to full book names
  before pythonbible runs, so the old-style citations in ISBE article
  bodies like `(Ex 6:20)` and `(Le 8:1-36)` are recognised. Example:
  the Aaron entry now extracts 35 refs (was 2).
- **15 new tests** across `tests/test_cross_refs.py`,
  `tests/test_rcl.py`, `tests/test_isbe.py` with three fixtures under
  `tests/fixtures/`:
  - `openbible_xref_sample.tsv` — 10 rows including comment header,
    OSIS range target, and unknown-book edge case.
  - `rcl_sample.csv` — 4 Sundays × 4 readings + trailing blank row,
    covering Advent/Ordinary/Easter with Art and Prayer columns that
    must NOT leak into the database.
  - `isbe_sample.html` — 3 entries (ATONEMENT/SABBATH/COVENANT) with
    embedded refs.
- **Data folders and licence files** under `data/openbible/`,
  `data/rcl/`, `data/isbe/` with attribution notes for CC-BY (OpenBible),
  CCT-terms-acknowledged-facts-only (RCL), and public-domain (ISBE).

### Why
- The sermon corpus now has per-sermon `bible_references` from 200+
  feeds but no external reference substrate to compare against. Adding
  these three datasets (all CC-BY or public domain) unlocks:
  passage-centrality scoring via cross-reference overlap; lectionary-
  adherence scoring per church (does this Anglican parish actually
  preach the RCL?); topical coverage joins via ISBE articles' passage
  bags. All three tables key on canonical 66-book names matching
  `bible_references.book` so joins are direct.

### Known limitations
- Vanderbilt blocks automated CSV downloads; `load-rcl` requires a
  manually-downloaded CSV passed via `--path`.
- ISBE fetcher is polite (~0.3s between requests), so a full ~10k
  entry pull takes roughly an hour. First-run uses `--limit-fetch N`
  for dev.
- BradyStephenson BibleData CSVs (CC-BY-NC-SA) are deliberately NOT
  imported — the existing `data/seeds/bible_books.yml` covers the
  book-level joins needed for Tier 1 analysis.

---

## 2026-04-21 (Dashboard visual fixes: preacher extraction, demographic scales, search default)

### Changed
- **Preacher extraction tightened.** `_looks_like_org` in `ingest/rss.py` now rejects emails/URLs (`@`, `https://`, `.com/.org/.au`), all-caps acronyms (`BPCWA`, `SHP`, `OPC`), lowercase slugs (`stbenedictsburwood`), show-title separators (`:`, ` - `), leading particles (`the Audiobook`), and mid-string acronyms (`New Covenant OPC`). Keywords extended with denominational adjectives (Anglican, Baptist, Catholic, Pentecostal, Presbyterian, Methodist, Lutheran, Uniting, Reformed, Orthodox, Evangelical, Adventist), common church-name components (Covenant, Campus, International, Global, Christ, Gospel, Grace, Trinity, Kingdom, Bible, Word, Life). Honorific prefix regex now allows `The Rev.`/`The Most Rev.`/`The Very Rev.` so clerical titles stay intact. Backfill nulled 15,985 existing rows (55,229 → 39,244); top 10 preachers are now genuine names (Michael Moyer, Pastor Adam Dragoon, Mike Neglia, Daniel King, Joel Radford, Rev Paul Mosiejczuk, John Paterson, The Rev. Br. Richard Edward Helmer, Kevin Phillips, Mikey Lynch) instead of BPCWA/stbenedictsburwood/clint@forwardministries.org.
- **Demographics tab chart scales fixed.** "No Religion" and "English only" moved out of the dominant-bar position into two KPI tiles (`Secular share of postcode`, `English-only share of postcode`). Religion bar chart renamed to "Religious affiliations at this postcode" and filters out the no-religion / secular / not-stated rows so the affiliated mix is readable. Language bar chart renamed to "Non-English languages spoken at home" and excludes `pseo` so community languages are visible at a useful scale.
- **Search tab default fixed.** Church multiselect no longer preselects all 2,271 churches (it rendered as an unreadable wall of red chips). Default is empty with "Choose options" placeholder and a "(leave empty to include all)" label — matches the existing Preachers filter pattern. Empty-selection semantics updated to include all churches.

### Why
- Critical visual review showed the Preachers tab was presenting RSS show-level authors as preachers (`<itunes:author>` at channel level leaked into per-item metadata when feeds didn't override it), and the Demographics charts were dominated by `No Religion` / `English only` bars that crushed every other category, and the Search tab was unusable on first load due to the 2,271-chip multiselect.

---

## 2026-04-21 (Demographics integration: SQL views, dashboard tab, Power BI tables)

### Added
- Four SQLite views in `db.py` bridging churches to ABS demographic data:
  - `v_church_postcode_religion` — long-form (church, religion, persons) at the church's postcode (~450k rows).
  - `v_church_postcode_language` — same shape for language (~635k rows).
  - `v_church_denomination` — best-guess denomination per church with priority `churches.denomination > AIS 2023 classification`, mapped to an ABS religion code. Covers 5,689 churches (inc. 689 feed-producing Australian churches).
  - `v_church_denom_alignment` — per-church alignment score: persons matching the denomination / persons-with-stated-religion at the postcode. 5,095 churches scored. Catholic avg 38.9%, Anglican max 62%, Jewish max 64%, Muslim max 71%.
- New **Demographics** tab in the Streamlit dashboard:
  - State + denomination filters, church picker.
  - Inferred denomination shown alongside raw.
  - Postcode religion and language bar charts (top 12), with the church's own denomination highlighted on the religion chart.
  - Alignment metric ("X% of stated-religion residents" + "matching/total persons").
  - Aggregate table: denominational footprint across all feed-producing churches (n, avg and max alignment %).
- **Denominational alignment** colour mode toggle on the Geography map — ramps light → deep blue with increasing alignment, grey for churches with no inferable denomination.
- Power BI TMDL tables (deploy via `scripts/deploy-model.ps1`):
  - `Dim Postcode` (distinct POAs from `abs_religion`).
  - `Fact Postcode Religion` / `Fact Postcode Language` (long form).
  - `Fact Church Alignment` (pulls `v_church_denom_alignment`).
  - `Dim Churches.Postcode` column added to the existing dimension.
  - Four new star-schema relationships wiring Dim Postcode to the two fact tables, churches to Dim Postcode, and Fact Church Alignment to Dim Churches.
  - New measures (`Demographics\Population`, `Demographics\Alignment`, `Demographics\Language` display folders): `Persons at Postcode`, `Persons With Stated Religion`, `Christian Persons at Postcode`, `Christian Share`, `No Religion Share`, `Avg Denom Alignment %`, `Median Denom Alignment %`, `Churches With Alignment`, `English-Only Share`.
- Two new tests: `test_init_creates_demographic_views` and `test_v_church_denom_alignment_computes_ratio` (synthetic postcode with known mix validates numerator, denominator, and ratio).

### Changed
- Dashboard loaders added: `load_postcode_religion`, `load_postcode_language`, `load_church_denominations`, `load_church_alignment`, `_run_param_query`.
- ABS short-code → display label dictionaries (`ABS_RELIGION_LABELS`, `ABS_LANGUAGE_LABELS`) for human-friendly axis labels while keeping the stored keys stable.
- Church meta line in the Demographics tab falls back to the inferred denomination when `churches.denomination` is NULL (avoids the `nan` display seen on ACNC-imported rows).

### Why
- All demographic data loaded today (abs_religion, abs_language, abs_poa_sa2, acnc_ais*) was isolated at the DB layer — 0 references from the dashboard or Power BI model. This lands the consumption path so the data is now actually usable from the UI.

---

## 2026-04-21 (ABS G13 language loaded from short-header parts)

### Added
- `abs_language` now holds 209,715 rows (41 languages × 2,643 POAs + 2,472 SA2s). English-speaking-only (`pseo`) and all non-English languages at home included. Top non-English languages nationally: Mandarin (685k), Arabic (367k), Vietnamese (321k), Cantonese (295k), Punjabi (239k), Greek (229k), Italian (228k), Hindi (197k), Spanish (171k).
- `import_language_short_header_csv` in `discovery/abs.py` — dedicated G13 loader that extracts the outermost `P*_Tot` persons totals per language while skipping gender splits (`M*`/`F*`) and proficiency sub-breakdowns (`_UOLSE_*`, `_SEO_*`, `_NS_*`).
- `_sniff_short_header_g13` autodetect in `import_language_csv` — the CLI `import-abs --table language` now transparently dispatches to short-header or long-header logic depending on the CSV shape. No new CLI flag required.

### Changed
- `_load_wide_persons_csv` and `_iter_persons_cells` parametrised on `suffix_pattern` and `skip_names` so different DataPack column conventions (religion `_Persons`/`_P`, language `_Tot`) share the same wide-to-long engine.
- `data/abs/README.md` updated with the G13 short-header invocation convention (run once per G13A-E; parts A+B return `cells_written=0` because they hold male-only columns, which is expected).

---

## 2026-04-21 (ACNC register refreshed + 2023 AIS financials and programs loaded)

### Added
- `data/acnc/datadotgov_ais23.csv` (36 MB) and `data/acnc/datadotgov_ais23_programs.csv` (27 MB) downloaded from the 2023 AIS dataset on data.gov.au.
- `acnc_ais`: 15,596 charity-year rows loaded via `import-ais --year 2023 --religious-only` (filtered to ABNs already present on churches). Covers gross income, revenue, donations, government grants, expenses, employee expenses, net assets, full-time/part-time/casual/volunteer counts, and per-state operating flags. Largest: Victorian Catholic Education Authority at $3.4B gross income.
- `acnc_ais_programs`: 24,600 program rows loaded via new `import-ais-programs` subcommand. Beneficiary flags (~28 Y/N columns per program) collapsed into a semicolon-delimited `beneficiaries` string; `overseas countries` stored as `countries`. Top classifications: Christianity (7,585), Religion and faith-based spirituality (2,104), Catholicism (1,313), Pentecostalism (1,263), Anglicanism (1,074).

### Changed
- Re-ran `import-registry --source acnc` against `data/acnc/datadotgov_main_2026-04-19.csv`: 17,973 rows matched, 17,973 updated, 0 inserted (every row reconciled to an existing church). All 17,753 ACNC-sourced churches now have `legal_name` populated.
- New `_cmd_import_ais_programs` in `cli.py` and `import_ais_programs_csv` in `discovery/acnc_ais.py` — the programs companion CSV previously had a schema and table but no loader.

---

## 2026-04-21 (ABS Census 2021 data loaded: religion + POA-SA2 concordance)

### Added
- `data/abs/2021_GCP_all_for_AUS_short-header.zip` (~583 MB) and `data/abs/asgs2021_correspondences.zip` (~33 MB) downloaded from abs.gov.au and data.gov.au respectively.
- G14 religion tables extracted and imported at both POA (2,643 postcodes) and SA2 (2,472 areas) granularity into `abs_religion` (148,335 cells).
- `CG_POA_2021_SA2_2021.xlsx` converted to CSV and imported into `abs_poa_sa2` (5,886 postcode-to-SA2 rows with population-weighted `ratio` for straddled postcodes).
- `openpyxl` added as a dev dependency to convert the ABS correspondence xlsx.

### Changed
- `discovery/abs.py` `_PERSONS_SUFFIX` now matches both `_Persons` (long-header) and `_P` (short-header) so the canonical short-header DataPack loads without renaming columns. Grand-total skip list extended (`tot_p`, `christianity_tot_p`, etc.).
- `_RATIO_COLS` extended with `ratio_from_to`, the column name the ASGS Ed.3 correspondence ships with.

### Not loaded
- G13 language (`abs_language` remains empty). The short-header DataPack splits G13 into G13A–G13E cross-tabs (language × English proficiency × age) with abbreviated column codes like `MSEO_UOLSE_VWorW` that don't map to the current wide-to-long religion importer. A future slice can either (a) grab the long-header DataPack for G13 or (b) build a dedicated G13-aware loader.

### Why
- The existing downstream joins (church → postcode → religion counts) were blocked on `abs_religion` + `abs_poa_sa2` being empty. With these loaded we can now weight postcode-level Anglican/Catholic/etc. populations against the 18,451 churches in the register and apportion SA2-level counts where a postcode straddles boundaries.

---

## 2026-04-20 (Split churches.name into display name and legal_name)

### Added
- `churches.legal_name` column (nullable TEXT) — holds the ACNC-registered legal entity name (e.g. `SIMPLYGOD CHURCH INCORPORATED`) so the operating/display `name` can be curated independently (`Grace Community Church`). Migration adds the column to existing DBs and backfills `legal_name = name` for `import_source = 'acnc'` rows.
- `upsert_church` now probes both `name` and `legal_name` columns with whichever identifiers the caller provides, so seed entries keyed on a display name can still match an existing ACNC row that only has the legal name populated.
- ACNC importer (`discovery/acnc.py`) writes the charity name to both `name` and `legal_name` on first insert, but on update passes `name = None` (preserves a curated display name) while refreshing `legal_name` from ACNC — which is authoritative for legal names. Match logic extended to `(name = ? OR legal_name = ?)`.
- Seed schema (`data/seeds/feeds.yml`) now supports an optional `legal_name` field. North Coast Church (Balcatta WA) and Grace Community Church (Connolly WA) added as new seed entries with both names populated.
- `tests/test_db.py` — `test_upsert_church_persists_legal_name`, `test_migration_backfills_legal_name_for_existing_acnc_rows`.
- `tests/test_acnc.py` — `test_import_acnc_csv_populates_legal_name`, `test_import_acnc_csv_preserves_curated_display_name`, `test_import_acnc_csv_matches_existing_by_legal_name`.

### Why
- ACNC register rows land as ALL-CAPS legal names (e.g. `NORTH COAST CHURCH INC`). That's useful for ABN/charity cross-referencing but unhelpful as a display label. Previously the one `name` column conflated the two, and a re-run of the ACNC importer could overwrite a curated display value. Splitting the columns lets display and legal identity evolve independently.

---

## 2026-04-20 (Site-content crawl pipeline — crawl4ai for church websites)

### Added
- `site_crawls` table — one row per distinct (normalised) church website with crawl outcome, output directory, page/byte counts, sitemap flag, duration, error detail, and first/last/attempt timestamps. Keyed on `UNIQUE(website)` so re-crawls update in place. Indexed on `status` and `last_crawled_at` for fast delta planning.
- `src/church_data/crawl/site.py` — project-owned port of the `/crawl4ai` skill script (`~/.claude/scripts/crawl4ai-site.py`), exposing `async crawl_site(base_url, out_dir, *, keep_images, organise, timeout, depth) -> CrawlResult`. Returns structured results instead of print-only, so the CLI can persist outcomes rather than scrape stdout. crawl4ai / patchright imports are lazy so `--dry-run` and unit tests don't need Chromium.
- `db.normalise_website` / `db.upsert_site_crawl` / `db.get_sites_needing_crawl` / `db.count_site_crawls` helpers. `get_sites_needing_crawl` treats never-crawled, stale (`--stale-days`), and optionally errored sites as candidates, and joins against `churches` for state/denomination filtering.
- CLI: `church-data crawl-sites [--state] [--denomination] [--limit] [--stale-days 30] [--retry-errors] [--concurrency 3] [--site-timeout 900] [--page-timeout 60] [--depth 2] [--out data/crawled] [--dry-run]`. Each site runs under an `asyncio.Semaphore` with a hard per-site wall-clock; results are upserted into `site_crawls` after every batch.
- `scripts/crawl4ai-site.py` — thin project-local CLI wrapper re-exporting the module, so the `/crawl4ai` slash command can be pointed at the project copy during development.
- `tests/test_site_crawler.py` (21 tests) covering the schema, `normalise_website` edge cases, `upsert_site_crawl` idempotence (including preservation of `first_crawled_at` across re-runs), `get_sites_needing_crawl` across never-crawled / stale / retry-errors / state-filter / blank-website cases, a CLI `--dry-run` smoke test, and pure-function markdown helpers.
- `[project.optional-dependencies] crawl = ["crawl4ai>=0.4"]` in `pyproject.toml` so the browser stack stays opt-in. Install with `uv pip install -e '.[crawl]' && python -m patchright install chromium`.

### Output layout
- One folder per site under `data/crawled/`: `{domain}_{YYYY-MM-DD}/` containing per-page markdown (optionally grouped by navigation section) plus `_navigation.md`. Matches the `/crawl4ai` skill's layout so content produced by either path stays consistent.

### Why
- Feed discovery answers "does this church publish a sermon podcast?"; full-site Markdown answers "what does this church actually say about itself" — service times, staff names, beliefs, ministries. Storing that as Markdown makes downstream extraction (theme tagging, staff matching, language detection) trivial compared with re-scraping HTML.
- The pipeline semantics (state machine + `--stale-days` delta) mirror the existing directory-crawl workflow so scheduling and resume behaviour is familiar: re-running `church-data crawl-sites` every N days refreshes only what needs refreshing.

### Not in this slice (deferred)
- File downloads (`--download-files` equivalent). The `/crawl4ai` skill supports PDF/document pulls; the project-owned module does not yet. Add behind a flag once v1 is stable.
- Replacing the in-module sitemap regex with `discovery.sitemap.discover_sitemaps()` so robots.txt / gzip / sitemap-index handling converges on the richer existing implementation.
- Any actual bulk run against the full 9k-site set — pilot at `--limit 10`, then 100, then 1000 before committing to the whole backlog.

---

## 2026-04-20 (ABS Census 2021 enrichment — religion, language, POA↔SA2)

### Added
- `abs_religion`, `abs_language` tables — long-format cells keyed on `(geography, geography_code, religion|language)` with a `persons` total. Covers POA, SA2, SA1, LGA, SA3, SA4, STE geographies via one table each.
- `abs_poa_sa2` concordance table — `(poa_code, sa2_code, sa2_name, ratio)`. The ratio is population-weighted so joins across POAs that straddle multiple SA2s apportion correctly instead of snap-to-one.
- `src/church_data/discovery/abs.py` — streaming loader for ABS General Community Profile DataPack CSVs (G14 religion, G13 language) and the ASGS Ed.3 POA_2021→SA2_2021 correspondence. Handles wide-to-long reshape, skips Male/Female splits and Total_Persons grand totals, strips optional `POA`/`SA2` prefixes on geography codes so joins against `churches.postcode` work without a dance. Resilient to ABS's `..` and `np` nullish markers.
- CLI: `church-data import-abs --table {religion|language|concordance} --csv PATH [--geography POA|SA2|...] [--dry-run]`.
- `tests/test_abs.py` (8 tests) and three small synthetic fixtures mimicking the real Census wide format. Tests include an end-to-end church→postcode→religion join to ensure the schema is actually joinable.
- `data/abs/README.md` — download instructions for the DataPack and correspondence files (both are large/manual — not auto-fetched).
- `data/abs/LICENCE.txt` — CC-BY 4.0 attribution for ABS data.

### Not in this slice (deferred)
- SEIFA 2021 XLSX ingest.
- SA2 boundary point-in-polygon for churches with lat/lon (more accurate than POA joins when available).

### Why
- Postcode-level religion counts let us compare a church's footprint to local adherence (e.g. "how many Anglicans live in this POA vs. how many Anglican churches?"). Language data opens the door to multicultural/migrant-church analysis without manual tagging.

---

## 2026-04-20 (ACNC AIS enrichment — financials, staff, operating states)

### Added
- `abn` and `postcode` columns on `churches` (TEXT, nullable, indexed). ABN is the natural join key to ACNC AIS and other charity-level datasets; postcode unlocks ABS Census geography joins. Migration-safe for existing DBs via `_CHURCH_MIGRATION_COLUMNS` in `src/church_data/db.py`.
- `db.upsert_church` now matches existing rows by ABN (when supplied) before falling back to name+city, so subsequent ACNC re-imports never create duplicates if the legal name is re-spelled.
- `src/church_data/discovery/acnc_ais.py` — streaming CSV importer for ACNC Annual Information Statement data (data.gov.au, one dataset per reporting year). Defensive snake_case column-alias resolution for year-on-year drift. Parses financials (gross income, revenue, donations, govt grants, expenses, employee expenses, net assets), staff counts (FT/PT/casual/volunteers), operating states, main activity, charity size, reporting period. Upserts on `(abn, ais_year)` — re-runs are idempotent.
- `acnc_ais` and `acnc_ais_programs` tables with composite PK `(abn, ais_year)` and FK-style abn link back to `churches`.
- CLI: `church-data import-ais --csv PATH [--year N] [--religious-only] [--dry-run]`. `--religious-only` restricts to ABNs already on a church row, keeping the table focused and small.
- `tests/test_acnc_ais.py` (7 tests) + `tests/fixtures/acnc_ais_sample.csv`. Two new tests in `tests/test_acnc.py` covering ABN/postcode persistence and ABN-based dedup on re-import.
- `data/acnc/LICENCE.txt` — CC-BY 3.0 AU attribution for ACNC data.

### Backfill
- Re-ran `import-registry --source acnc` against `data/acnc/datadotgov_main_2026-04-19.csv`. 17,973 rows updated. Coverage on the live DB: 17,753/18,451 churches now have an ABN (96%) and 16,052 have a postcode (87%). The remaining 698/2,399 churches (OSM-only or manually curated) stay without — expected.

### Why
- Register-only metadata (name, website, address) can't answer "how big is this church?" or "how many volunteers does it rely on?". AIS adds the first cut of that for medium+large charities, and volunteer/staff counts for everyone. See `reports/` for the dashboard surfacing of these fields (next PR).

---

## 2026-04-19 (Seed expansion — reformed/independent/ethnic networks + Eastern Catholic/Orthodox/African)

### Added
- 26 new directory entries (workstream 3) in `data/seeds/denominations.yml` covering networks previously missing from the seed: FIEC Australia, Acts 29, Christian Reformed Churches of Australia (CRCA), Vineyard Churches Australia, Every Nation Australia, International Network of Churches (INC), Greek Orthodox Archdiocese of Australia, Antiochian Orthodox, Coptic Orthodox, Christian Brethren (NSW/VIC/QLD/WA state assemblies), Wesleyan Methodist Church of Australia, Church of the Nazarene Australia, and Chinese Christian Churches Association of Australia.
- 33 further entries (workstream 4) covering: Eastern Catholic sui iuris churches (Maronite, Melkite, Ukrainian, Chaldean, Syro-Malabar), Korean Presbyterian Church of Australia (KPCA), African Pentecostal networks (RCCG, Winners' Chapel / Living Faith, MFM, Christ Apostolic Church), Geneva Push (AU reformed church-planting network), additional Orthodox jurisdictions (Russian/ROCOR, Serbian, Macedonian, Romanian, Assyrian Church of the East), Diocese of the Southern Cross (2022 GAFCON-aligned Anglican breakaway), Congregational Federation of Australia, Apostolic / Acts Global Churches, Foursquare Australia, Calvary Chapel Australia, Christian Churches (Restoration movement), Plymouth Brethren Christian Church, Free Methodist, Mennonite Church Australia, Quakers, and Church of God.
- 16 further entries (workstream 5) covering additional Pentecostal movements (CRC Churches International, Revival Fellowship, United Pentecostal Church Australia, Christian Life Churches International, Potter's House Christian Fellowship) and conservative Presbyterian splinters distinct from the mainline PCA (Presbyterian Church of Eastern Australia / PCEA, Free Presbyterian Church of Australia, Reformed Presbyterian Church of Australia, Evangelical Presbyterian Church).
- Most networks get both a `/churches/` and a `/find-a-church/` (or equivalent) candidate so the crawler picks up whichever path the site actually serves. URLs are best-guess; 404s and parse failures surface in `crawl_state` for triage. Total directory count now: **157** (up from 82), across 60 distinct denomination labels.

---

## 2026-04-19 (Massive church-dataset expansion — four new discovery paths)

### Added
- `src/church_data/discovery/triage.py` — rule-based classifier for churches sitting at `feed_type='unknown'`. Uses AU TLDs, Australian state/capital tokens, church/Bible/sermon keywords (reused from `validators.py`), and optional feed revalidation to promote to `australian_church` / reclassify to `non_australian` / `podcast` / `non_christian`, or leave as `unknown` with rationale in `triage_notes`.
- `src/church_data/discovery/acnc.py` — streaming CSV importer for the ACNC religious-charity register (data.gov.au "ACNC Register" dataset). Filters to AU religious entities, normalises state names, upserts as `feed_type='metadata_only'` with `import_source='acnc'`. Includes a `discover_feeds_for_imports()` helper that probes each row's website via existing `crawler.find_feeds_for_site` and promotes to `australian_church` on the first validated feed.
- `src/church_data/discovery/osm.py` — OpenStreetMap Overpass importer for Christian places-of-worship. Queries per-state via ISO-3166-2 codes, 30s inter-state pause, exponential backoff retries on 429/504. Parses name, address, website, denomination, and lat/lon from OSM tags.
- `src/church_data/discovery/podbean.py` — Podbean Christianity category scraper. Derives `{slug}.podbean.com/feed.xml` per podcast card and matches candidates to target churches by name-token overlap.
- `youtube.search_youtube_for_church()` — opt-in YouTube search fallback (gated behind `--enable-yt-search` or `ENABLE_YT_SEARCH=1`). Scrapes the channel-filter search page, extracts UC-prefix IDs from `ytInitialData`, scores each candidate by name-token match + AU location hints, and rejects ambiguous top-two matches.
- `triage_notes` and `import_source` columns on `churches` (migration-safe for existing DBs).
- CLI commands: `triage-unknown`, `import-registry --source {acnc|osm}`, `backfill-feeds --source {website|youtube|podbean|all}`.
- 60+ new directory entries in `data/seeds/denominations.yml`: Catholic (26 archdioceses/dioceses across all states), Lutheran (LCA), Seventh-day Adventist (national + 7 state conferences), Salvation Army, Uniting (5 synods), remaining 15 Anglican dioceses not yet seeded, and non-denominational networks (Hillsong, C3, Planetshakers, CityLife, ACC). Total directory count: 82 (up from 19).
- Tests: `tests/test_triage.py` (9), `tests/test_acnc.py` (7), `tests/test_osm.py` (5), `tests/test_podbean.py` (6), plus 5 new tests in `tests/test_youtube_discovery.py` and a smoke test for `denominations.yml` in `tests/test_directory_crawler.py`. Full suite: 118 passing.

### Execution order (ops playbook)
1. `church-data triage-unknown` (optionally `--revalidate` for the stubborn tail).
2. `church-data crawl-all` — picks up all 82 directory seeds with no code change.
3. `church-data import-registry --source acnc --csv data/acnc/datadotgov_main_<date>.csv` then `import-registry --source osm`.
4. `church-data backfill-feeds --source all --enable-yt-search` to convert `metadata_only` rows into `australian_church` wherever a feed is discoverable.
5. `church-data dedup` after every step.

---

## 2026-04-19 (Delta ingest with fetch-state tracking)

### Added
- Fetch-state columns on `churches` table: `last_fetched_at`, `last_fetched_status`, `last_sermon_date`, `etag`, `last_modified`. Drive delta behaviour without joining `feed_ingest_log`.
- `_migrate_church_columns()` in-place ALTER TABLE migration for the new columns.
- Indexes on `churches.feed_type` and `churches.last_fetched_at`.
- `db.update_fetch_state()` helper to record outcome of each fetch.
- `pipeline.IngestFilter` dataclass with fields: `feed_types`, `skip_recent_hours`, `never_fetched_only`, `stale_only`, `church_id`, `limit`.
- `pipeline.select_feeds_to_ingest()` — composable filter builder that returns the matching church rows.
- `rss.FeedFetch` dataclass and `rss.fetch_feed()` — HTTP conditional GET with `If-None-Match` / `If-Modified-Since` headers. Returns `not_modified=True` on HTTP 304 so the parser can be skipped entirely.
- `rss.parse_feed_source()` — parse an already-fetched body, avoiding a second round-trip in the ingest path.
- `rss._entry_to_sermon()` — extracted entry→sermon conversion so both `parse_feed` and `parse_feed_source` share logic.
- CLI flags on `church-data ingest`: `--full`, `--feed-type`, `--church-id`, `--skip-recent-hours`, `--force`, `--never-fetched`, `--stale-only`, `--limit`, `--dry-run`.
- Pre-flight plan printout: `Ingest plan: N feeds match filter` shows the count before fetching.

### Changed
- `church-data ingest` default behaviour now filters to `feed_type='australian_church'` only (154 feeds instead of 671) and skips feeds successfully fetched in the last 6 hours. Use `--full` for all feed types, `--force` to ignore recency, `--feed-type X` to override.
- `ingest_church()` now uses conditional GET, writes fetch-state on every outcome (success, parse_error, http_error, empty, not_modified), and tracks the latest `sermon_date` per feed.

### Delta ingest results (2026-04-19)
- 153 Australian-church feeds processed, 150 succeeded (98%), 3 HTTP errors, 1 other error.
- 21,111 new sermons added in this run.
- Database totals: 53,655 sermons, 20,844 Bible references, 58,977 theme tags.
- St Alban's Anglican Belmore (the manually-added Logos Sermons feed) ingested 54 sermons.

---

## 2026-04-19 (Sitemap discovery + YouTube as a sermon source)

### Added
- `src/church_data/discovery/sitemap.py` — new module for sitemap-first discovery at both the church-site and directory levels. Reads `robots.txt` for `Sitemap:` directives, falls back to well-known paths (`/sitemap.xml`, `/sitemap_index.xml`, `/wp-sitemap.xml`, `/sitemap.xml.gz`), recurses into sitemap-index files up to 3 levels, and handles transport-gzip and `.gz`-suffixed bodies. Malformed XML returns an empty list rather than raising. Bounded by `max_urls=5000` and `max_depth=3`.
- `src/church_data/discovery/youtube.py` — new module for YouTube channel discovery. `detect_youtube_links()` scans HTML for `@handle`, `/channel/UC…`, `/c/name`, `/user/name`, and `/embed/<id>` URL shapes across both `<a href>` and `<iframe src>`. `resolve_channel_id()` returns the ID directly for `/channel/` URLs and fetches + regex-extracts from the `ytInitialData` JSON for every other shape (cached per URL via LRU). `build_feed_url()` and `channel_feeds_from_html()` complete the pipeline into YouTube's per-channel Atom feed.
- `--no-sitemap` flag on the `crawl-directory` and `crawl-all` CLI commands (sitemap pass is on by default).
- `tests/test_sitemap.py` (19 tests), `tests/test_youtube_discovery.py` (15 tests), `tests/test_dedup.py` (5 tests), and a `tests/fixtures/youtube_atom.xml` fixture with a matching YouTube-Atom test in `tests/test_rss.py`. Full suite is now 85 passing.

### Changed
- `src/church_data/discovery/crawler.py` `find_feeds_for_site()` now runs a sitemap-first pre-pass (filtered against sermon/podcast path patterns) before the existing `_CANDIDATE_PATHS` probe, and runs a YouTube-link scan on every page it fetches. Both passes are opt-out via `use_sitemap` and `detect_youtube` parameters.
- `src/church_data/discovery/directory_crawler.py` `crawl_directory()` and `crawl_and_discover()` consult the directory site's sitemap for parish-path URLs as a supplementary source of candidates when anchors on the directory page are sparse.
- `src/church_data/discovery/dedup.py` `normalise_url()` now preserves per-host identity params (`channel_id`, `v`, `list` on `youtube.com` / `youtu.be`). Without this carve-out every YouTube channel feed collapsed to the same normalised string and looked like a duplicate.
- `src/church_data/ingest/rss.py` now falls back to `<media:content url="…">` for `audio_url` and `<media:thumbnail url="…">` for `image_url` when the iTunes-specific tags are absent. This unlocks YouTube Atom ingest through the existing pipeline with no schema changes.

### Notes
- Sydney Anglicans verification (`sydneyanglicans.net`): the diocese `sitemap.xml` returns `200 OK` with `Content-Length: 0` and there is no `/parishes` page. The existing `/livestreams` entry in `denominations.yml` remains the right listing URL. The sitemap pass pays off at the parish-site level — e.g. `norwest.org` exposes a WordPress-generated sitemap index with a dedicated `sermons-sitemap.xml`.
- No database schema changes. `feed_type` keeps its existing classification taxonomy (`australian_church`, `podcast`, `media`, `non_australian`, `non_christian`, `unknown`). YouTube-sourced feeds are identifiable by URL pattern (`youtube.com/feeds/videos.xml?channel_id=`).

---

## 2026-04-19 (Power BI measure top-up)

### Added
- `Themes[Theme Weighted Score]` — sum of confidence; matches the Streamlit overview's "top themes" ranking.
- `Sermons[Sermons Last 90 Days]` — trailing-90-day count, aligning with the dashboard's recency window.
- `Sermons[Sermons per Preacher]` and `Sermons[Top Preacher]` — preacher-level summary measures for the Preachers tab.
- `Sermons[Days Since Latest Sermon]` — recency measure usable per-church for dormant flags.
- `Sermons[% Sermons with Bible Refs]` and `Sermons[% Sermons with Themes]` — data-quality KPIs.
- `BibleReferences[Verse Reference Count]` — uses VerseStart/VerseEnd to count verses, not just citations.
- `BibleReferences[Most Cited Passage]` — Book + Chapter ranking (sibling to `Most Cited Book`).

---

## 2026-04-18 (Directory-to-feed crawler)

### Added
- `src/church_data/discovery/directory_crawler.py` — new directory crawling module that replaces brittle CSS selectors with broad link extraction plus smart filtering. Extracts every `<a href>` from a directory page, filters out social media, utility, same-domain, and file-download links, then scores candidates by Australian TLD and church keywords. Handles pagination via `rel="next"` or anchor text patterns.
- `crawl-directory` CLI command: `church-data crawl-directory --url URL --denomination X [--state NSW] [--dry-run]`.
- `crawl-all` CLI command: iterates through all entries in `denominations.yml`, with optional `--denomination` and `--state` filters.
- `crawl_state` table: tracks which church URLs have been processed per directory, enabling resumability across interruptions. Columns: `directory_url`, `denomination`, `state`, `church_url`, `church_name`, `status` (pending/feeds_found/no_feeds/error), `feed_urls` (JSON), `error_detail`, `processed_at`. Unique constraint on `(directory_url, church_url)`.
- `db.upsert_crawl_state()`, `db.get_processed_church_urls()`, `db.count_crawl_state()` helper functions.
- `state` and `js_rendered` fields added to `DirectorySpec` dataclass.

### Changed
- `data/seeds/denominations.yml` restructured with `state` fields on every entry. Added Anglican directories for VIC, QLD, TAS, ACT. Updated Sydney Anglican URL from `/churches` (404) to `/livestreams` (143 churches listed).

### Proof of concept
- Sydney Anglicans (`https://sydneyanglicans.net/livestreams`) extracts 106 candidate church websites with confidence scoring, top results all `.org.au` Anglican church domains.

---

## 2026-04-18 (Feed finder and deduplication)

### Added
- `src/church_data/discovery/dedup.py` — deduplication module with URL normalisation (strip tracking params, www prefix, trailing slashes) and name similarity matching (SequenceMatcher with noise-word removal). Two modes: `find_url_duplicates()` for safe auto-merge, `find_name_duplicates()` for flagged review.
- `dedup` CLI command: `church-data dedup [--dry-run] [--threshold 0.92]` to find and merge duplicate church records.
- Podcast Index API support in finder: `search_podcast_index()` uses the free podcastindex.org API when `PODCAST_INDEX_KEY`/`PODCAST_INDEX_SECRET` environment variables are set.
- Pipeline auto-dedup: `run_find_feeds` now runs URL deduplication after adding new feeds.

### Changed
- `find_duplicates()` default name threshold raised from 0.75 to 0.92 to prevent false positives (e.g. different campuses of same network, different churches with similar generic names).
- Pipeline auto-dedup only merges URL duplicates (safe); name matches require explicit `church-data dedup` review.

---

## 2026-04-18 (Power BI semantic model)

### Added
- `powerbi/church_data.bim` — offline Tabular semantic model authored via the Microsoft Power BI Modeling MCP server. Covers the full SQLite schema as a star-like layout: `Churches` (dim), `Sermons` (fact), `BibleReferences`, `Themes`, `FeedIngestLog` (facts), `IngestionRuns`, `FeedCandidates` (ops), and a generated `DimDate` (2000-01-01 through 2030-12-31, marked as the model's date table).
- 8 relationships wiring `Sermons` to `Churches` and `DimDate` (active on `SermonDate`, inactive on `PublishedAt`), `BibleReferences`/`Themes` to `Sermons`, and `FeedIngestLog` to `Churches`/`IngestionRuns`.
- 56 DAX measures organised in display folders across 6 tables:
  - Churches: counts, coverage %, active/dormant churches (rolling 90/180d).
  - Sermons: counts, duration totals/averages, YTD/PY/YoY/Trailing 12M/Last 30 Days time intelligence.
  - BibleReferences: counts, OT/NT split with shares, most-cited book.
  - Themes: counts, average confidence, most frequent theme.
  - FeedIngestLog: attempts/successes/failures, success rate, volume totals, duration health.
  - IngestionRuns: run counts, last run, average run duration.
- Partitions use Power Query M with `Odbc.Query` pointing at `E:\CodeProjects\church_data\data\church_data.db` (SQLite3 ODBC driver expected on the Windows host).
- `powerbi/tmdl/` — same model serialised as TMDL (Tabular Model Definition Language) folder for git-friendly diffs.

---

## 2026-04-18 (Phase 3: Expanded church discovery)

### Added
- Expanded iTunes search queries from 16 to 45, adding state-specific searches for all Australian states and territories (WA, VIC, TAS, SA, NT, QLD, ACT, NSW), plus additional denomination and supplementary queries.
- Expanded denominational directories from 4 to 16, adding Baptist, Presbyterian, Anglican, Churches of Christ, Uniting, and Pentecostal directories for VIC, QLD, WA, SA, and TAS.
- Created `scripts/auto_classify.py` for pattern-based auto-classification of discovered feeds using Australian location names, denomination keywords, and known church network names.
- Increased `max_itunes_queries` from 8 to 50 in the find-feeds pipeline.
- Discovered 670 new podcast feeds via expanded iTunes search.
- Auto-classified 82 new Australian churches with denomination and state metadata, 42 non-Australian, and 115 podcasts.
- Geocoded 74 new church locations via Nominatim.
- Total: 125 Australian churches across 12 denominations and 7 states/territories, 103 geocoded.

---

## 2026-04-18 (Dashboard surfaces extended metadata)

### Added
- **Overview tab**: "Top preachers" and "Top sermon series" bar charts rendered side by side, ranked by sermon count and styled to match the existing IBCS palette.
- **Drill-through sermon list**: `preacher`, `series_name`, and `episode_number` columns alongside the existing title/author/reference columns.
- **Search tab**: new "Preachers" multi-select filter (leave empty to include all). Result table now shows `preacher`, `series_name`, and `episode_number` columns.
- **Preachers tab** (new): coverage metrics, top-30 preachers bar chart, and a drill-down selectbox. Selecting a preacher shows: total sermons / distinct churches / first & latest sermon, per-year sermon volume, top Bible books, top themes, church affiliation table, and a recent-sermons list. Scoped to the 216 preachers attributed across 2,798 Australian-church sermons.

### Changed
- `load_bible_refs_with_sermons` now selects `s.preacher`, `s.series_name`, and `s.episode_number` so the drill-through list can surface them.
- `load_themes` now selects `s.preacher` so the Preachers tab can build per-preacher theme breakdowns.

---

## 2026-04-18 (Sermon metadata backfill)

### Added
- `src/church_data/extract/title.py` — heuristic parser for sermon titles that extracts series name, episode number and preacher from common patterns (e.g. `"Romans Pt 3: Grace"`, `"Week 5 - Faith"`, `"Trust in God by Pastor John Smith"`, `"All Things for Good (Rev Jane Doe)"`). Conservative by design: returns `None` for anything ambiguous rather than guessing. Rejects scripture-reference prefixes (e.g. `"Romans 8:28 - ..."`) as series candidates.
- `scripts/backfill_sermon_metadata.py` — backfill script with three passes: (1) `--cleanup` first-pass NULLs bare-numeric series and org-name preachers retained from the looser original extractor, (2) RSS re-parse that fills NULL metadata columns on existing sermon rows by GUID, and (3) title-parser fallback for rows the feed does not cover. Supports `--no-fetch`, `--cleanup`, and `--dry-run`.
- Ingest pipeline now applies the title parser after RSS parsing, so new sermons pick up preacher/series/episode from titles when the feed doesn't carry the iTunes tags.
- `tests/test_title.py` covering the title parser's happy paths and false-positive guards.
- Per-feed HTTP timeout (20s) in the RSS fetcher via `httpx.get`. Replaces `feedparser.parse(url)`'s built-in (unbounded) fetch, which hung the first full backfill on a slow/dead feed for 15+ minutes.

### Changed
- `rss._preacher` rejects organisation / channel names: any value containing the words *Church, Chapel, Cathedral, Parish, Congregation, Assembly, Ministries, Ministry, Society, Association, Fellowship, Radio, Broadcasting, Corporation, Centre, Center, Podcast, Network, Channel, Media, Productions, Studios, Foundation, Institute, College, Seminary* (among others), anything prefixed with *St*/*Saint*, and single-token suspicious values (*Podcast*, *Sermons*, *X-preaching*) is treated as a channel owner rather than a speaker.
- `rss._series_name` rejects bare-numeric `<itunes:season>` values; those episodes leave `series_name` NULL and keep only the numeric season in `episode_number`.

### Backfill results (125+ churches, 671 feeds re-parsed, 32,544 sermons)
- `preacher` filled on 40.1% of rows (genuine speakers — e.g. Michael Moyer, Adam Dragoon, Mike Neglia).
- `image_url` filled on 62.6%, `episode_number` on 43.5%, `keywords` on 19.5%.
- `series_name` filled on 9.8% (e.g. Living Hope, Deuteronomy, Signs | Jesus's Miracles).
- `transcript_url` filled on 1.2% (Podcasting 2.0 adoption still sparse).

---

## 2026-04-18 (Extended sermon metadata)

### Added
- New `sermons` columns: `preacher`, `series_name`, `episode_number`, `image_url`, `keywords`, `transcript_url`.
- In-place migration in `init_db` that applies `ALTER TABLE ADD COLUMN` for each new field when running against an existing database (no-op on fresh databases).
- RSS parser extracts the new fields defensively: item-level `<itunes:author>` into `preacher`, `<itunes:season>` or Podcasting 2.0 `<podcast:season name>` into `series_name`, `<itunes:episode>` into `episode_number`, per-item `<itunes:image>` into `image_url`, `<itunes:keywords>` (falling back to `<category>` tags) into `keywords`, and Podcasting 2.0 `<podcast:transcript>` into `transcript_url`.
- Indexes on `sermons.preacher` and `sermons.series_name`.
- RSS and DB tests cover the new fields, and a migration test verifies an old schema is upgraded in place.

---

## 2026-04-18 (Phase 2: Visualisation and data quality)

### Added
- Added `feed_type` column to churches table to classify feeds as `australian_church`, `podcast`, `media`, `non_australian`, or `non_christian`.
- Created `data/seeds/church_backfill.yml` with curated classification for all 116 feeds.
- Created `scripts/backfill_metadata.py` to apply metadata corrections and geocode new locations.
- Backfilled denomination, city, and state for 43 identified Australian churches across 7 denominations and 7 states/territories.
- Geocoded 23 additional church locations via Nominatim.
- **Bible tab**: Old and New Testament GitHub-contribution-style heatmaps showing reference counts per book per year, with books in canonical order.
- **Geography tab**: Interactive map with church locations, plus state-level small multiples comparing top Bible books and top themes per state.
- **Denominations tab**: Small-multiple charts comparing Bible book and theme distributions across denominations, plus normalised cross-denomination heatmap.
- **Drill-through tab**: Book-to-chapter-to-verse hierarchical exploration. Select a book to see chapter distribution and denomination breakdown, drill into a chapter for verse-level analysis, and view the full sermon list citing that passage.
- Applied IBCS (International Business Communication Standards) styling across all charts: neutral grey palette, horizontal bars sorted by value, consistent scales across small multiples, semantic highlighting, no chart junk.

### Changed
- Dashboard now filters to Australian church feeds only (`feed_type = 'australian_church'`), excluding podcasts, media, non-Australian, and non-Christian content from analytical views.
- Restructured dashboard tabs: Overview, Bible, Drill-through, Geography, Denominations, Themes, Search.
- Replaced `plotly.express` usage with `plotly.graph_objects` for finer IBCS control.
- Overview tab now shows denomination breakdown, sermon volume over time, and formatted metrics.
- Themes tab now uses stacked area with top-8 themes for readability, plus denomination-theme heatmap.
- All data tables now use `hide_index=True` for cleaner presentation.

---

## 2026-04-18 (Phase 1: Pipeline)

### Added
- Merged `claude/church-sermon-rss-extractor-cc7HT` branch into master: full Phase 1 pipeline with RSS ingest, metadata extraction, Bible reference parsing, theme tagging, feed discovery, and Streamlit dashboard.
- Merged `claude/create-readme-review-6TwlW` branch: comprehensive README, architecture review, code review, Git strategy, and user requirements documentation.
- Created `CLAUDE.md` with project conventions (Australian English, uv, Python 3, file organisation rules, changelog requirements).
- Initialised SQLite database and seeded 6 church feeds from `data/seeds/feeds.yml`.
- Ran first ingest: 120 sermons ingested from InChurch feed, 42 theme tags extracted. 4 of 6 seed feeds are dead/broken (circa 2017 URLs).
- Created `changelog.md` and `changelog.csv`.
