"""Command-line entry points."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Optional

from . import config, db
from .ingest import pipeline


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _cmd_init_db(args: argparse.Namespace) -> int:
    path = db.init_db()
    print(f"Initialised database at {path}")
    return 0


def _cmd_seed(args: argparse.Namespace) -> int:
    feeds_path = Path(args.feeds) if args.feeds else config.SEEDS_DIR / "feeds.yml"
    if not feeds_path.exists():
        print(f"Seed file not found: {feeds_path}", file=sys.stderr)
        return 1
    db.init_db()
    with db.connect() as conn:
        count = pipeline.seed_from_file(conn, str(feeds_path))
    print(f"Seeded {count} churches from {feeds_path}")
    return 0


def _cmd_ingest(args: argparse.Namespace) -> int:
    db.init_db()

    # Build IngestFilter from CLI args
    feed_types: list[str] | None = None
    if args.full:
        feed_types = []  # empty list = no filter = all feed_types
    elif args.feed_type:
        feed_types = [t.strip() for t in args.feed_type.split(",") if t.strip()]

    skip_recent = 0.0 if args.force else float(args.skip_recent_hours)

    f = pipeline.IngestFilter(
        feed_types=feed_types,
        skip_recent_hours=skip_recent,
        never_fetched_only=args.never_fetched,
        stale_only=args.stale_only,
        church_id=args.church_id,
        limit=args.limit,
    )

    with db.connect() as conn:
        matched = pipeline.select_feeds_to_ingest(conn, f)
        print(f"Ingest plan: {len(matched)} feeds match filter")
        if args.dry_run:
            for c in matched[:50]:
                last = c["last_fetched_at"] or "never"
                print(f"  #{c['id']:4}  {c['name'][:50]:50}  last={last}  status={c['last_fetched_status'] or '-'}")
            if len(matched) > 50:
                print(f"  ... and {len(matched) - 50} more")
            return 0

        if not matched:
            print("Nothing to ingest.")
            return 0

        stats = pipeline.run_ingest(conn, filter=f)
        if args.geocode:
            updated = pipeline.geocode_churches(conn)
            print(f"Geocoded {updated} churches")

    print(
        f"feeds_processed={stats.feeds_processed} "
        f"sermons_added={stats.sermons_added} "
        f"bible_refs={stats.bible_refs_added} "
        f"themes={stats.themes_added} "
        f"errors={stats.errors}"
    )
    return 0 if stats.errors == 0 else 2


def _cmd_log(args: argparse.Namespace) -> int:
    """Show per-feed ingest results from the most recent run."""
    db.init_db()
    with db.connect() as conn:
        run_id = args.run_id
        if run_id is None:
            row = conn.execute(
                "SELECT id FROM ingestion_runs WHERE command = 'ingest' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                print("No ingest runs found.", file=sys.stderr)
                return 1
            run_id = row["id"]

        logs = conn.execute(
            """SELECT l.*, c.name AS church_name
                 FROM feed_ingest_log l
                 JOIN churches c ON c.id = l.church_id
                WHERE l.run_id = ?
             ORDER BY l.status, l.sermons_added DESC""",
            (run_id,),
        ).fetchall()

        if not logs:
            print(f"No feed logs for run {run_id}.")
            return 0

        # Summary counts.
        status_counts: dict[str, int] = {}
        total_found = 0
        total_added = 0
        for log in logs:
            s = log["status"]
            status_counts[s] = status_counts.get(s, 0) + 1
            total_found += log["sermons_found"]
            total_added += log["sermons_added"]

        print(f"Run #{run_id} — {len(logs)} feeds")
        print(f"  Status breakdown: {', '.join(f'{k}={v}' for k, v in sorted(status_counts.items()))}")
        print(f"  Total sermons found: {total_found}, added: {total_added}")
        print()

        if args.status:
            logs = [l for l in logs if l["status"] == args.status]

        for log in logs:
            line = (
                f"  [{log['status']:>11}] {log['church_name'][:40]:<40} "
                f"found={log['sermons_found']:>4} added={log['sermons_added']:>4} "
                f"refs={log['bible_refs_added']:>3} themes={log['themes_added']:>3} "
                f"({log['duration_ms']:>5}ms)"
            )
            if log["error_detail"]:
                line += f"  ERR: {log['error_detail'][:80]}"
            print(line)
    return 0


def _cmd_find_feeds(args: argparse.Namespace) -> int:
    db.init_db()
    with db.connect() as conn:
        stats = pipeline.run_find_feeds(conn, dry_run=args.dry_run)
    print(
        f"itunes_searched={stats['itunes_searched']} "
        f"itunes_found={stats['itunes_found']} "
        f"known_probed={stats['known_probed']} "
        f"known_valid={stats['known_valid']} "
        f"total_validated={stats['total_validated']} "
        f"total_rejected={stats['total_rejected']} "
        f"churches_added={stats['churches_added']} "
        f"errors={stats['errors']}"
    )
    return 0


def _cmd_discover(args: argparse.Namespace) -> int:
    db.init_db()
    with db.connect() as conn:
        stats = pipeline.run_discover(conn, dry_run=args.dry_run)
    print(
        f"directory_hits={stats['directory_hits']} "
        f"candidate_feeds={stats['candidate_feeds']} "
        f"validated={stats['validated']} "
        f"errors={stats['errors']}"
    )
    return 0


def _cmd_crawl_directory(args: argparse.Namespace) -> int:
    from .discovery import directory_crawler

    db.init_db()
    with db.connect() as conn:
        progress = directory_crawler.crawl_and_discover(
            conn,
            url=args.url,
            denomination=args.denomination,
            state=args.state,
            max_pages=args.max_pages,
            resume=not args.no_resume,
            dry_run=args.dry_run,
            use_sitemap=not args.no_sitemap,
        )
    print(
        f"candidates={progress.candidate_churches} "
        f"feeds_found={progress.feeds_found} "
        f"validated={progress.feeds_validated} "
        f"errors={progress.errors} "
        f"skipped={progress.skipped_existing}"
    )
    return 0


def _cmd_crawl_all(args: argparse.Namespace) -> int:
    from .discovery import directories, directory_crawler

    db.init_db()
    specs = directories.load_directory_specs()
    if args.denomination:
        specs = [s for s in specs if s.denomination.lower() == args.denomination.lower()]
    if args.state:
        specs = [s for s in specs if s.state and s.state.upper() == args.state.upper()]

    if not specs:
        print("No matching directory specs found.")
        return 0

    print(f"Crawling {len(specs)} directories...")
    totals = directory_crawler.CrawlProgress()
    with db.connect() as conn:
        for spec in specs:
            print(f"\n=== {spec.denomination} ({spec.state or '-'}) {spec.url} ===")
            progress = directory_crawler.crawl_and_discover(
                conn,
                url=spec.url,
                denomination=spec.denomination,
                state=spec.state,
                max_pages=args.max_pages,
                resume=not args.no_resume,
                dry_run=args.dry_run,
                use_sitemap=not args.no_sitemap,
            )
            print(
                f"  candidates={progress.candidate_churches} "
                f"validated={progress.feeds_validated} "
                f"errors={progress.errors}"
            )
            totals.candidate_churches += progress.candidate_churches
            totals.feeds_found += progress.feeds_found
            totals.feeds_validated += progress.feeds_validated
            totals.errors += progress.errors
            totals.skipped_existing += progress.skipped_existing

    print(
        f"\nTotal: candidates={totals.candidate_churches} "
        f"feeds_found={totals.feeds_found} "
        f"validated={totals.feeds_validated} "
        f"errors={totals.errors} "
        f"skipped={totals.skipped_existing}"
    )
    return 0


def _cmd_dedup(args: argparse.Namespace) -> int:
    from .discovery import dedup

    db.init_db()
    with db.connect() as conn:
        groups = dedup.find_duplicates(conn, name_threshold=args.threshold)
        if not groups:
            print("No duplicates found.")
            return 0
        print(f"Found {len(groups)} duplicate groups:")
        for g in groups:
            canonical = conn.execute(
                "SELECT name FROM churches WHERE id = ?", (g.canonical_id,)
            ).fetchone()
            for dupe_id in g.duplicate_ids:
                dupe = conn.execute(
                    "SELECT name FROM churches WHERE id = ?", (dupe_id,)
                ).fetchone()
                print(f"  #{dupe_id} {dupe['name']} -> #{g.canonical_id} {canonical['name']} ({g.reason})")
        if args.dry_run:
            print(f"\n[dry-run] Would merge {sum(len(g.duplicate_ids) for g in groups)} records.")
        else:
            removed = dedup.merge_duplicates(conn, groups)
            print(f"\nMerged {removed} duplicate records.")
    return 0


def _cmd_import_registry(args: argparse.Namespace) -> int:
    """Bulk-import churches from the ACNC register or OSM Overpass."""
    db.init_db()
    if args.source == "acnc":
        from .discovery import acnc

        if not args.csv:
            print("--csv PATH is required for --source acnc", file=sys.stderr)
            return 1
        csv_path = Path(args.csv)
        if not csv_path.exists():
            print(f"CSV not found: {csv_path}", file=sys.stderr)
            return 1
        with db.connect() as conn:
            stats = acnc.import_acnc_csv(
                conn,
                csv_path,
                state=args.state,
                limit=args.limit,
                dry_run=args.dry_run,
            )
            print(
                f"rows_read={stats.rows_read} "
                f"rows_matched={stats.rows_matched} "
                f"inserted={stats.inserted} "
                f"updated={stats.updated} "
                f"skipped_no_name={stats.skipped_no_name}"
                + (" [dry-run]" if args.dry_run else "")
            )
            if args.discover_feeds and not args.dry_run:
                fs = acnc.discover_feeds_for_imports(
                    conn, import_source="acnc", state=args.state, limit=args.limit,
                )
                print(
                    f"feed-discovery attempted={fs['attempted']} "
                    f"feeds_found={fs['feeds_found']} "
                    f"validated={fs['validated']} "
                    f"errors={fs['errors']}"
                )
        return 0

    if args.source == "osm":
        from .discovery import osm, acnc

        states = [args.state] if args.state else None
        with db.connect() as conn:
            stats = osm.import_osm(
                conn,
                states=states,
                limit=args.limit,
                dry_run=args.dry_run,
            )
            print(
                f"states_queried={stats.states_queried} "
                f"elements_seen={stats.elements_seen} "
                f"records_parsed={stats.records_parsed} "
                f"inserted={stats.inserted} "
                f"updated={stats.updated} "
                f"errors={stats.errors}"
                + (" [dry-run]" if args.dry_run else "")
            )
            if args.discover_feeds and not args.dry_run:
                fs = acnc.discover_feeds_for_imports(
                    conn, import_source="osm", state=args.state, limit=args.limit,
                )
                print(
                    f"feed-discovery attempted={fs['attempted']} "
                    f"feeds_found={fs['feeds_found']} "
                    f"validated={fs['validated']} "
                    f"errors={fs['errors']}"
                )
        return 0

    print(f"Unknown source: {args.source}", file=sys.stderr)
    return 1


def _backfill_probe_site(row, args, pb_catalog):
    """Run the full website/youtube/podbean probe for one row.

    Pure function used inside a ThreadPoolExecutor — returns a dict with
    the chosen feed (or None), which source promoted it, and error count.
    No DB writes here; the caller owns the connection.
    """
    from .discovery import crawler, validators, youtube as yt, podbean as pb

    result = {
        "id": row["id"],
        "name": row["name"],
        "chosen_feed": None,
        "source": None,
        "errors": 0,
    }

    if args.source in ("website", "all"):
        try:
            feeds = crawler.find_feeds_for_site(row["website"])
        except Exception as exc:
            logging.warning("find_feeds failed for %s: %s", row["website"], exc)
            result["errors"] += 1
            feeds = []
        for feed_url in feeds:
            try:
                if validators.validate_feed(feed_url).is_valid:
                    result["chosen_feed"] = feed_url
                    result["source"] = "website"
                    return result
            except Exception:
                continue

    if args.source in ("youtube", "all"):
        try:
            yt_feed = yt.search_youtube_for_church(
                row["name"], city=row["city"], state=row["state"],
                enable=args.enable_yt_search,
            )
        except Exception as exc:
            logging.warning("youtube search failed for %s: %s", row["name"], exc)
            result["errors"] += 1
            yt_feed = None
        if yt_feed:
            try:
                if validators.validate_feed(yt_feed).is_valid:
                    result["chosen_feed"] = yt_feed
                    result["source"] = "youtube"
                    return result
            except Exception:
                pass

    if pb_catalog and args.source in ("podbean", "all"):
        match = pb.match_podcasts_to_church(
            pb_catalog, church_name=row["name"], city=row["city"]
        )
        if match:
            try:
                if validators.validate_feed(match.feed_url).is_valid:
                    result["chosen_feed"] = match.feed_url
                    result["source"] = "podbean"
            except Exception:
                pass

    return result


def _cmd_backfill_feeds(args: argparse.Namespace) -> int:
    """Find feeds for churches with a website but no rss_feed_url.

    Uses a ThreadPoolExecutor with a wall-clock timeout per site so that
    any individual site that hangs (slow servers, deep sitemap walks,
    stuck YouTube resolves) is skipped rather than stopping the whole run.
    """
    import concurrent.futures as cf

    from .discovery import podbean as pb

    db.init_db()
    with db.connect() as conn:
        where = ["website IS NOT NULL", "rss_feed_url IS NULL"]
        params: list = []
        if args.state:
            where.append("state = ?")
            params.append(args.state.upper())
        if args.feed_type:
            where.append("feed_type = ?")
            params.append(args.feed_type)
        query = (
            "SELECT id, name, city, state, website FROM churches WHERE "
            + " AND ".join(where)
        )
        if args.limit:
            query += f" LIMIT {int(args.limit)}"

        rows = conn.execute(query, params).fetchall()
        attempted = promoted_website = promoted_youtube = promoted_podbean = errors = 0
        timeouts = 0

        pb_catalog: list = []
        if args.source in ("podbean", "all"):
            try:
                pb_catalog = pb.fetch_category(max_pages=args.podbean_pages)
                print(f"Loaded {len(pb_catalog)} Podbean podcasts from category")
            except Exception as exc:
                print(f"Podbean fetch failed: {exc}", file=sys.stderr)

        per_site_timeout = float(args.site_timeout)
        workers = max(1, int(args.workers))
        print(
            f"Backfill plan: {len(rows)} rows, workers={workers}, "
            f"per-site timeout={per_site_timeout:.0f}s"
        )

        def _save(result, row):
            nonlocal promoted_website, promoted_youtube, promoted_podbean, errors
            chosen_feed = result["chosen_feed"]
            errors += result["errors"]
            if not chosen_feed:
                return
            # Tally the promotion source for telemetry even on dry-run.
            if result["source"] == "website":
                promoted_website += 1
            elif result["source"] == "youtube":
                promoted_youtube += 1
            elif result["source"] == "podbean":
                promoted_podbean += 1
            if args.dry_run:
                return
            # rss_feed_url is UNIQUE: if another row already owns this
            # feed, note it in triage_notes rather than colliding.
            existing = conn.execute(
                "SELECT id FROM churches WHERE rss_feed_url = ? AND id != ?",
                (chosen_feed, row["id"]),
            ).fetchone()
            if existing:
                conn.execute(
                    """UPDATE churches
                          SET triage_notes = COALESCE(triage_notes || ';', '')
                                             || ?,
                              updated_at = datetime('now')
                        WHERE id = ?""",
                    (f"backfill-dup-of:{existing['id']}", row["id"]),
                )
            else:
                try:
                    conn.execute(
                        """UPDATE churches
                              SET rss_feed_url = ?,
                                  feed_type = 'australian_church',
                                  updated_at = datetime('now')
                            WHERE id = ?""",
                        (chosen_feed, row["id"]),
                    )
                except Exception as exc:
                    logging.warning(
                        "backfill save failed for #%s (%s): %s",
                        row["id"], row["name"], exc,
                    )
                    errors += 1

        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(_backfill_probe_site, row, args, pb_catalog): row
                for row in rows
            }
            for fut in cf.as_completed(futures):
                row = futures[fut]
                attempted += 1
                try:
                    result = fut.result(timeout=per_site_timeout)
                except cf.TimeoutError:
                    timeouts += 1
                    fut.cancel()
                    continue
                except Exception as exc:
                    errors += 1
                    logging.warning(
                        "probe crashed for #%s (%s): %s",
                        row["id"], row["name"], exc,
                    )
                    continue
                _save(result, row)
                # Commit every 20 rows so a kill mid-run doesn't lose
                # most progress.
                if not args.dry_run and attempted % 20 == 0:
                    conn.commit()

        if not args.dry_run:
            conn.commit()

    total_promoted = promoted_website + promoted_youtube + promoted_podbean
    print(
        f"attempted={attempted} "
        f"promoted_total={total_promoted} "
        f"website={promoted_website} "
        f"youtube={promoted_youtube} "
        f"podbean={promoted_podbean} "
        f"timeouts={timeouts} "
        f"errors={errors}"
        + (" [dry-run]" if args.dry_run else "")
    )
    return 0


def _cmd_import_ais(args: argparse.Namespace) -> int:
    """Load ACNC Annual Information Statement CSV into acnc_ais."""
    from .discovery import acnc_ais

    db.init_db()
    csv_path = Path(args.csv)
    if not csv_path.exists():
        print(f"CSV not found: {csv_path}", file=sys.stderr)
        return 1

    with db.connect() as conn:
        only_abns: set[str] | None = None
        if args.religious_only:
            only_abns = acnc_ais.load_religious_abns(conn)
            if not only_abns:
                print(
                    "WARNING: --religious-only set but no ABNs on churches yet. "
                    "Run `import-registry --source acnc` first.",
                    file=sys.stderr,
                )

        stats = acnc_ais.import_ais_csv(
            conn,
            csv_path,
            ais_year=args.year,
            only_abns=only_abns,
            dry_run=args.dry_run,
        )
    print(
        f"rows_read={stats.rows_read} "
        f"rows_parsed={stats.rows_parsed} "
        f"inserted={stats.inserted} "
        f"updated={stats.updated}"
        + (" [dry-run]" if args.dry_run else "")
    )
    return 0


def _cmd_import_ais_programs(args: argparse.Namespace) -> int:
    """Load ACNC AIS programs companion CSV into acnc_ais_programs."""
    from .discovery import acnc_ais

    db.init_db()
    csv_path = Path(args.csv)
    if not csv_path.exists():
        print(f"CSV not found: {csv_path}", file=sys.stderr)
        return 1

    with db.connect() as conn:
        only_abns: set[str] | None = None
        if args.religious_only:
            only_abns = acnc_ais.load_religious_abns(conn)

        stats = acnc_ais.import_ais_programs_csv(
            conn, csv_path, ais_year=args.year,
            only_abns=only_abns, dry_run=args.dry_run,
        )
    print(
        f"rows_read={stats.rows_read} "
        f"rows_parsed={stats.rows_parsed} "
        f"inserted={stats.inserted} "
        f"updated={stats.updated} "
        f"skipped_no_abn={stats.skipped_no_abn} "
        f"skipped_no_name={stats.skipped_no_name}"
        + (" [dry-run]" if args.dry_run else "")
    )
    return 0


def _cmd_import_abs(args: argparse.Namespace) -> int:
    """Load ABS Census DataPack CSVs (religion, language, concordance)."""
    from .discovery import abs as abs_mod

    db.init_db()
    csv_path = Path(args.csv)
    if not csv_path.exists():
        print(f"CSV not found: {csv_path}", file=sys.stderr)
        return 1

    with db.connect() as conn:
        if args.table == "religion":
            stats = abs_mod.import_religion_csv(
                conn, csv_path, geography=args.geography, dry_run=args.dry_run
            )
        elif args.table == "language":
            stats = abs_mod.import_language_csv(
                conn, csv_path, geography=args.geography, dry_run=args.dry_run
            )
        elif args.table == "concordance":
            stats = abs_mod.import_poa_sa2_concordance(
                conn, csv_path, dry_run=args.dry_run
            )
        else:  # pragma: no cover — argparse choices gates this
            print(f"Unknown table: {args.table}", file=sys.stderr)
            return 1

    print(
        f"rows_read={stats.rows_read} "
        f"cells_written={stats.cells_written} "
        f"skipped_no_code={stats.rows_skipped_no_code}"
        + (" [dry-run]" if args.dry_run else "")
    )
    return 0


def _cmd_triage_unknown(args: argparse.Namespace) -> int:
    from .discovery import triage

    db.init_db()
    with db.connect() as conn:
        stats = triage.run_triage(
            conn,
            revalidate=args.revalidate,
            limit=args.limit,
            dry_run=args.dry_run,
        )
    print(
        f"inspected={stats.inspected} "
        f"australian_church={stats.promoted_australian_church} "
        f"non_australian={stats.reclassified_non_australian} "
        f"podcast={stats.reclassified_podcast} "
        f"non_christian={stats.reclassified_non_christian} "
        f"left_unknown={stats.left_unknown} "
        f"revalidated={stats.revalidated} "
        f"errors={stats.errors}"
        + (" [dry-run]" if args.dry_run else "")
    )
    return 0


def _cmd_crawl_sites(args: argparse.Namespace) -> int:
    """Crawl church websites into clean Markdown (delta-aware pipeline).

    One row per distinct website is written to the ``site_crawls`` table so
    re-runs skip anything crawled within ``--stale-days`` and only retry
    errors when ``--retry-errors`` is set.
    """
    import asyncio

    db.init_db()
    out_root = Path(args.out).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    with db.connect() as conn:
        plan = db.get_sites_needing_crawl(
            conn,
            stale_days=args.stale_days,
            include_errors=args.retry_errors,
            state=args.state,
            denomination=args.denomination,
            websites=args.website or None,
            limit=args.limit,
        )
        status_breakdown = db.count_site_crawls(conn)

    print(
        f"Crawl plan: {len(plan)} sites to crawl  "
        f"(existing state: {', '.join(f'{k}={v}' for k, v in sorted(status_breakdown.items())) or 'none'})"
    )
    print(
        f"  stale_days={args.stale_days} retry_errors={args.retry_errors} "
        f"concurrency={args.concurrency} site_timeout={args.site_timeout}s out={out_root}"
    )

    if args.dry_run:
        for row in plan[:50]:
            last = row["last_crawled_at"] or "never"
            print(
                f"  #{row['church_id']:>5}  {row['name'][:45]:<45}  "
                f"{row['website'][:60]:<60}  last={last}  status={row['status'] or '-'}"
            )
        if len(plan) > 50:
            print(f"  ... and {len(plan) - 50} more")
        return 0

    if not plan:
        print("Nothing to crawl.")
        return 0

    # Import here so `--dry-run` works without the [crawl] extra installed.
    try:
        from .crawl.site import crawl_site
    except ImportError as exc:
        print(
            "crawl4ai is not installed. Run `uv pip install -e '.[crawl]'` "
            "and `python -m patchright install chromium` first.\n"
            f"(import error: {exc})",
            file=sys.stderr,
        )
        return 2

    sem = asyncio.Semaphore(max(1, int(args.concurrency)))
    results: list[tuple[dict, object]] = []

    def _recover_partial(website: str, error: str):
        """Walk ``out_root`` for a matching run_dir and count .md files.

        Used when the outer asyncio wall-clock fires (or crawl_site raises)
        to rescue a run that left disk output behind. One folder per domain
        now, so match on the (www-stripped) hostname directly.
        """
        from .crawl.site import CrawlResult
        from .crawl.focused import domain_slug

        host = domain_slug(website)
        run_dir = None
        if host:
            candidate = out_root / host
            if candidate.exists():
                run_dir = candidate

        md_files = []
        bytes_written = 0
        if run_dir and run_dir.exists():
            md_files = list(run_dir.rglob("*.md"))
            bytes_written = sum(p.stat().st_size for p in md_files)

        pages = len(md_files)
        return CrawlResult(
            base_url=website,
            output_dir=run_dir,
            status="partial" if pages > 0 else "error",
            pages_crawled=pages,
            bytes_written=bytes_written,
            error=error,
        )

    async def _run_one(row: dict):
        website = row["website"]
        async with sem:
            try:
                coro = crawl_site(
                    website,
                    out_root,
                    keep_images=True,
                    organise=True,
                    timeout=args.page_timeout,
                    depth=args.depth,
                    max_concurrent=args.per_site_concurrency,
                    memory_threshold_percent=args.memory_threshold,
                )
                result = await asyncio.wait_for(coro, timeout=args.site_timeout)
            except asyncio.TimeoutError:
                result = _recover_partial(
                    website, f"site_timeout after {args.site_timeout}s"
                )
            except Exception as exc:
                result = _recover_partial(
                    website, f"{type(exc).__name__}: {exc}"
                )
            results.append((row, result))
            return result

    async def _run_all():
        tasks = [_run_one(row) for row in plan]
        await asyncio.gather(*tasks, return_exceptions=False)

    # Record the attempt start before each batch lands, so a ctrl-c mid-run
    # still leaves a paper trail.
    with db.connect() as conn:
        now = _now_iso()
        for row in plan:
            db.upsert_site_crawl(
                conn,
                {
                    "website": row["website"],
                    "church_id": row["church_id"],
                    "status": "pending",
                    "last_attempt_at": now,
                },
            )
        conn.commit()

    asyncio.run(_run_all())

    # Persist results.
    succeeded = partial = no_pages = errored = 0
    with db.connect() as conn:
        for row, result in results:
            now = _now_iso()
            last_crawled = now if result.status in ("success", "partial") else None
            db.upsert_site_crawl(
                conn,
                {
                    "website": row["website"],
                    "church_id": row["church_id"],
                    "status": result.status,
                    "output_dir": (
                        str(result.output_dir.relative_to(out_root.parent))
                        if result.output_dir else None
                    ),
                    "pages_crawled": result.pages_crawled,
                    "pages_failed": result.pages_failed,
                    "bytes_written": result.bytes_written,
                    "had_sitemap": int(result.had_sitemap) if result.had_sitemap is not None else None,
                    "duration_s": result.duration_s,
                    "error_detail": result.error,
                    "first_crawled_at": last_crawled,
                    "last_crawled_at": last_crawled,
                    "last_attempt_at": now,
                },
            )
            print(
                f"site={row['website']} status={result.status} "
                f"pages={result.pages_crawled} failed={result.pages_failed} "
                f"bytes={result.bytes_written} secs={result.duration_s:.1f}"
                + (f" err={result.error[:80]}" if result.error else "")
            )
            if result.status == "success":
                succeeded += 1
            elif result.status == "partial":
                partial += 1
            elif result.status == "no_pages":
                no_pages += 1
            else:
                errored += 1
        conn.commit()

    print(
        f"\nsucceeded={succeeded} partial={partial} no_pages={no_pages} errors={errored}"
    )
    # Per-site errors (timeouts, anti-bot blocks, 4xx) are routine and must
    # not poison the pipeline. Catastrophic failures (crawl4ai import, DB
    # unavailable) are handled earlier via explicit `return 1/2`.
    return 0


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dns_prescreen_plan(plan: list[dict], timeout: float = 2.0) -> list[dict]:
    """Drop sites whose hostnames don't resolve. NXDOMAIN sites otherwise burn
    ~5min each in sitemap-discovery retries before site_timeout fires.

    Marks dropped rows as ``status='error'`` with ``error_detail='dns_nxdomain'``
    in ``site_crawls`` so a follow-up ``probe-dns`` can confirm/re-test.
    """
    import socket
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from urllib.parse import urlparse

    def _resolves(url: str) -> bool:
        host = (urlparse(url).hostname or url).strip()
        if not host:
            return False
        try:
            socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
            return True
        except (socket.gaierror, OSError):
            return False

    keep: list[dict] = []
    drop: list[dict] = []
    with ThreadPoolExecutor(max_workers=16) as pool:
        socket.setdefaulttimeout(timeout)
        try:
            futs = {pool.submit(_resolves, row["website"]): row for row in plan}
            for fut in as_completed(futs):
                row = futs[fut]
                if fut.result():
                    keep.append(row)
                else:
                    drop.append(row)
        finally:
            socket.setdefaulttimeout(None)

    if drop:
        print(f"DNS pre-screen: skipping {len(drop)} unresolvable site(s):")
        for row in drop:
            print(f"  - {row['website']}")
        now = _now_iso()
        with db.connect() as conn:
            for row in drop:
                db.upsert_site_crawl(
                    conn,
                    {
                        "website": row["website"],
                        "church_id": row["church_id"],
                        "status": "error",
                        "error_detail": "dns_nxdomain",
                        "last_attempt_at": now,
                    },
                )
            conn.commit()

    # Preserve original plan order.
    keep_set = {row["website"] for row in keep}
    return [row for row in plan if row["website"] in keep_set]


def _cmd_crawl_focused(args: argparse.Namespace) -> int:
    """Category-targeted crawl: sermons, beliefs, governance, staff, about."""
    import asyncio

    db.init_db()
    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)

    with db.connect() as conn:
        plan = db.get_sites_needing_crawl(
            conn,
            stale_days=args.stale_days,
            include_errors=args.retry_errors,
            state=args.state,
            denomination=args.denomination,
            websites=args.website or None,
            name_contains=args.name_contains or None,
            limit=args.limit,
        )
    if args.dry_run:
        print(f"Plan: {len(plan)} site(s) would be focus-crawled")
        for row in plan[:30]:
            print(f"  {row['website']} (church_id={row['church_id']})")
        if len(plan) > 30:
            print(f"  ... and {len(plan) - 30} more")
        return 0

    if not plan:
        print("No sites match the plan filter.")
        return 0

    if not args.skip_dns_prescreen:
        plan = _dns_prescreen_plan(plan, timeout=args.dns_prescreen_timeout)
        if not plan:
            print("No DNS-resolvable sites in plan after pre-screen.")
            return 0

    try:
        from .crawl.focused import crawl_site_focused
    except ImportError as exc:
        print(
            "crawl4ai is not installed. Run `uv pip install -e '.[crawl]'` "
            "and `python -m patchright install chromium` first.\n"
            f"(import error: {exc})",
            file=sys.stderr,
        )
        return 2

    categories = None
    if args.categories:
        categories = tuple(c.strip() for c in args.categories.split(",") if c.strip())

    sem = asyncio.Semaphore(max(1, int(args.concurrency)))
    results: list[tuple[dict, object]] = []

    async def _run_one(row: dict):
        website = row["website"]
        async with sem:
            try:
                coro = crawl_site_focused(
                    website,
                    out_root,
                    categories=categories,
                    keep_images=True,
                    keep_raw=args.keep_raw,
                    timeout=args.page_timeout,
                    max_concurrent=args.per_site_concurrency,
                    memory_threshold_percent=args.memory_threshold,
                    probe_live=not args.skip_head_probe,
                )
                result = await asyncio.wait_for(coro, timeout=args.site_timeout)
            except asyncio.TimeoutError:
                from .crawl.focused import FocusedCrawlResult
                result = FocusedCrawlResult(
                    base_url=website,
                    status="error",
                    error=f"site_timeout after {args.site_timeout}s",
                )
            except Exception as exc:
                from .crawl.focused import FocusedCrawlResult
                result = FocusedCrawlResult(
                    base_url=website,
                    status="error",
                    error=f"{type(exc).__name__}: {exc}",
                )
            results.append((row, result))
            return result

    async def _run_all():
        tasks = [_run_one(row) for row in plan]
        await asyncio.gather(*tasks, return_exceptions=False)

    print(
        f"Focused crawl: {len(plan)} sites, "
        f"concurrency={args.concurrency} site_timeout={args.site_timeout}s "
        f"out={out_root}"
    )
    # Pending-state writes so ctrl-c mid-run leaves a trail.
    with db.connect() as conn:
        now = _now_iso()
        for row in plan:
            db.upsert_site_crawl(
                conn,
                {
                    "website": row["website"],
                    "church_id": row["church_id"],
                    "status": "pending",
                    "last_attempt_at": now,
                },
            )
        conn.commit()

    asyncio.run(_run_all())

    succeeded = partial = no_pages = errored = 0
    with db.connect() as conn:
        for row, result in results:
            now = _now_iso()
            last_crawled = now if result.status in ("success", "partial") else None
            cats = getattr(result, "categories", {}) or {}
            db.upsert_site_crawl(
                conn,
                {
                    "website": row["website"],
                    "church_id": row["church_id"],
                    "status": result.status,
                    "output_dir": (
                        str(result.output_dir.relative_to(out_root.parent))
                        if result.output_dir else None
                    ),
                    "pages_crawled": result.pages_crawled,
                    "pages_failed": result.pages_failed,
                    "bytes_written": result.bytes_written,
                    "had_sitemap": int(result.had_sitemap) if result.had_sitemap is not None else None,
                    "duration_s": result.duration_s,
                    "error_detail": result.error,
                    "sermons_pages": cats.get("sermons", 0),
                    "beliefs_pages": cats.get("beliefs", 0),
                    "governance_pages": cats.get("governance", 0),
                    "staff_pages": cats.get("staff", 0),
                    "about_pages": cats.get("about", 0),
                    "first_crawled_at": last_crawled,
                    "last_crawled_at": last_crawled,
                    "last_attempt_at": now,
                },
            )
            cats_summary = ",".join(f"{k}={v}" for k, v in cats.items() if v)
            print(
                f"site={row['website']} status={result.status} "
                f"pages={result.pages_crawled} "
                f"feeds={len(getattr(result, 'feeds_found', []) or [])} "
                f"cats=[{cats_summary}] "
                f"secs={result.duration_s:.1f}"
                + (f" err={result.error[:80]}" if result.error else "")
            )
            if result.status == "success":
                succeeded += 1
            elif result.status == "partial":
                partial += 1
            elif result.status == "no_pages":
                no_pages += 1
            else:
                errored += 1
        conn.commit()

    print(
        f"\nsucceeded={succeeded} partial={partial} no_pages={no_pages} errors={errored}"
    )
    # Per-site errors (timeouts, anti-bot blocks, 4xx) are routine and must
    # not poison the pipeline. Catastrophic failures (crawl4ai import, DB
    # unavailable) are handled earlier via explicit `return 1/2`.
    return 0


def _cmd_probe_dns(args: argparse.Namespace) -> int:
    """Bulk DNS probe every distinct church website."""
    from .discovery import dns_probe

    db.init_db()
    with db.connect() as conn:
        where = ["website IS NOT NULL AND website != ''"]
        params: list = []
        if args.state:
            where.append("state = ?")
            params.append(args.state.upper())
        if args.denomination:
            where.append("LOWER(denomination) = LOWER(?)")
            params.append(args.denomination)
        if args.feed_type:
            where.append("feed_type = ?")
            params.append(args.feed_type)

        # Filter out already-probed sites unless --force.
        if not args.force:
            where.append(
                "website NOT IN (SELECT website FROM site_dns "
                "WHERE probed_at > datetime('now', '-' || ? || ' days'))"
            )
            params.append(str(args.stale_days))

        query = (
            "SELECT DISTINCT website, id AS church_id FROM churches WHERE "
            + " AND ".join(where)
        )
        if args.limit:
            query += f" LIMIT {int(args.limit)}"
        rows = conn.execute(query, params).fetchall()

    if args.dry_run:
        print(f"Plan: DNS-probe {len(rows)} websites")
        for r in rows[:30]:
            print(f"  {r['website']} (church_id={r['church_id']})")
        if len(rows) > 30:
            print(f"  ... and {len(rows) - 30} more")
        return 0
    if not rows:
        print("No sites to probe.")
        return 0

    websites = [r["website"] for r in rows]
    church_ids = {r["website"]: r["church_id"] for r in rows}
    print(
        f"Probing {len(websites)} websites at workers={args.workers} "
        f"timeout={args.timeout}s"
    )
    records = dns_probe.probe_websites(
        websites, workers=args.workers, timeout=args.timeout,
    )
    raw_root = Path(args.raw_out)
    write_snapshots = not args.no_write_raw
    if write_snapshots:
        raw_root.mkdir(parents=True, exist_ok=True)

    ok = err = 0
    with db.connect() as conn:
        for website, rec in records.items():
            row_payload = rec.to_row(
                website=website,
                church_id=church_ids.get(website),
            )
            dns_probe.upsert_dns(conn, row_payload)
            if write_snapshots and rec.host:
                dns_probe.write_dns_snapshot(
                    raw_root,
                    domain=rec.host.removeprefix("www."),
                    row=row_payload,
                )
            if rec.errors and not rec.a and not rec.mx:
                err += 1
            else:
                ok += 1
        conn.commit()
    print(f"ok={ok} errors={err} total={len(records)}")
    return 0 if err == 0 else 2


def _cmd_extract_sites(args: argparse.Namespace) -> int:
    """Post-process data/webs/raw/{domain}/ into data/webs/processed/{domain}/."""
    from .crawl import post_process, summary as summary_mod

    db.init_db()
    out_root = Path(args.root)
    processed_root = Path(args.out)
    if not out_root.exists():
        print(f"Raw crawl root not found: {out_root}", file=sys.stderr)
        return 1
    processed_root.mkdir(parents=True, exist_ok=True)

    # Domain folders = direct children of --root that contain a crawl.json.
    # Skip anything else (stray _raw/, processed/, raw/, etc.).
    domain_dirs = sorted(
        p for p in out_root.iterdir()
        if p.is_dir() and (p / "crawl.json").exists()
    )
    if args.domain:
        domain_dirs = [p for p in domain_dirs if p.name in set(args.domain)]
    if args.limit:
        domain_dirs = domain_dirs[: int(args.limit)]

    if args.dry_run:
        print(f"Plan: extract {len(domain_dirs)} site(s)")
        for p in domain_dirs[:30]:
            print(f"  {p.name}")
        if len(domain_dirs) > 30:
            print(f"  ... and {len(domain_dirs) - 30} more")
        return 0
    if not domain_dirs:
        print("No domain folders with crawl.json found.")
        return 0

    # Pre-fetch website → church_id mapping so each row can carry the FK.
    with db.connect() as conn:
        church_map: dict[str, int] = {}
        for r in conn.execute("SELECT id, website FROM churches WHERE website IS NOT NULL"):
            host = urlparse_host(r["website"])
            if host:
                church_map.setdefault(host, r["id"])

    total_pages = total_links = total_emails = total_feeds = 0
    errors = 0
    with db.connect() as conn:
        for dd in domain_dirs:
            try:
                result = post_process.extract_domain(dd, out_dir=processed_root)
            except Exception as exc:
                logging.warning("extract crashed for %s: %s", dd.name, exc)
                errors += 1
                continue
            total_pages += result.n_pages
            total_links += result.n_links
            total_emails += result.n_emails
            total_feeds += result.n_rss_links + result.n_podcast_links + result.n_youtube_links
            row = result.to_row(church_id=church_map.get(result.domain))
            post_process.upsert_extract(conn, row)
            # Consolidated summary.json — pulls from churches, site_crawls,
            # site_dns, site_extracts + the on-disk crawl.json.
            try:
                summary_mod.write_domain_summary(
                    conn,
                    result.domain,
                    raw_domain_dir=dd,
                    processed_domain_dir=processed_root / result.domain,
                )
            except Exception as exc:
                logging.warning(
                    "summary.json failed for %s: %s", result.domain, exc,
                )
            print(
                f"domain={dd.name} pages={result.n_pages} links={result.n_links} "
                f"emails={result.n_emails} yt={result.n_youtube_links} "
                f"podcast={result.n_podcast_links} rss={result.n_rss_links} "
                f"socials={result.n_socials}"
                + (f" errors={len(result.errors)}" if result.errors else "")
            )
        conn.commit()

    print(
        f"\nextracted={len(domain_dirs) - errors} errors={errors} "
        f"total_pages={total_pages} total_links={total_links} "
        f"total_emails={total_emails} total_feed_candidates={total_feeds}"
    )
    # Per-domain extract errors are routine (malformed HTML, missing md).
    # Pipeline must continue — downstream phases operate on the processed
    # domains that did succeed.
    return 0


def urlparse_host(url: str) -> str:
    """Return the bare host (www. stripped) for a church website URL."""
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()
    return host.removeprefix("www.")


def _cmd_ingest_site_links(args: argparse.Namespace) -> int:
    """Ingest youtube/podcasts/feeds JSON from processed/ into site_links."""
    import json
    from urllib.parse import urlparse

    db.init_db()
    processed_root = Path(args.root)
    if not processed_root.exists():
        print(f"Processed root not found: {processed_root}", file=sys.stderr)
        return 1

    domain_dirs = sorted(p for p in processed_root.iterdir() if p.is_dir())
    if args.domain:
        domain_dirs = [p for p in domain_dirs if p.name in set(args.domain)]

    # website (host) → church_id map, same style as extract-sites.
    with db.connect() as conn:
        church_map: dict[str, int] = {}
        for r in conn.execute(
            "SELECT id, website FROM churches WHERE website IS NOT NULL"
        ):
            host = urlparse_host(r["website"])
            if host:
                church_map.setdefault(host, r["id"])

    # kind-on-disk → DB kind (podcasts.json holds kind='podcast', etc.)
    KIND_FILES = {
        "youtube": "youtube",
        "podcasts": "podcast",
        "feeds": "rss",
    }

    total_rows = 0
    per_domain_rows: list[tuple[str, int]] = []
    with db.connect() as conn:
        for dd in domain_dirs:
            domain = dd.name
            church_id = church_map.get(domain)
            # Group by (kind, target) across all of this domain's link records
            # so source_count reflects how many pages link out to each URL.
            grouped: dict[tuple[str, str], dict] = {}
            for fname, db_kind in KIND_FILES.items():
                fpath = dd / f"{fname}.json"
                if not fpath.exists():
                    continue
                try:
                    rows = json.loads(fpath.read_text(encoding="utf-8"))
                except Exception as exc:
                    logging.warning("read %s failed: %s", fpath, exc)
                    continue
                for r in rows:
                    target = r.get("target") or ""
                    if not target:
                        continue
                    key = (db_kind, target)
                    entry = grouped.get(key)
                    if entry is None:
                        host = (urlparse(target).hostname or "").lower().removeprefix("www.")
                        grouped[key] = {
                            "church_id": church_id,
                            "domain": domain,
                            "kind": db_kind,
                            "target": target,
                            "host": host,
                            "label": r.get("label") or None,
                            "category": r.get("category") or None,
                            "source_page": r.get("source_page") or None,
                            "source_count": 1,
                        }
                    else:
                        entry["source_count"] += 1
                        if not entry["label"] and r.get("label"):
                            entry["label"] = r.get("label")

            for entry in grouped.values():
                db.upsert_site_link(conn, entry)
            rowcount = len(grouped)
            total_rows += rowcount
            per_domain_rows.append((domain, rowcount))

            if args.verbose and rowcount:
                print(f"domain={domain} site_links={rowcount} church_id={church_id}")

        conn.commit()

        # Summary breakdown
        breakdown = db.count_site_links(conn)

    print(f"\ningested total_rows_upserted={total_rows} across {len(domain_dirs)} domains")
    for kind in ("youtube", "podcast", "rss", "social"):
        counts = breakdown.get(kind, {})
        if counts:
            parts = ", ".join(f"{s}={n}" for s, n in sorted(counts.items()))
            print(f"  {kind:8s} {parts}")
    return 0


_APPLE_PODCAST_ID_RE = __import__("re").compile(r"/id(\d+)")
_RSS_FALSE_POSITIVE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico")
_RSS_FALSE_POSITIVE_HOSTS = ("validator.w3.org",)


def _resolve_apple_podcast(target: str, client) -> tuple[str, str]:
    """Return (status, feed_url_or_error) for an Apple Podcasts URL.

    Uses iTunes /lookup?id=N which returns ``feedUrl`` directly — no fuzzy
    text search, no country rigmarole.
    """
    m = _APPLE_PODCAST_ID_RE.search(target)
    if not m:
        return ("error", "no id in url")
    pid = m.group(1)
    try:
        resp = client.get(
            "https://itunes.apple.com/lookup", params={"id": pid}, timeout=15
        )
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results") or []
        if not results:
            return ("unresolvable", "itunes: no results for id")
        feed = results[0].get("feedUrl")
        if not feed:
            return ("unresolvable", "itunes: no feedUrl on item")
        return ("ok", feed)
    except Exception as exc:
        return ("error", f"itunes lookup: {exc}")


def _cmd_resolve_site_feeds(args: argparse.Namespace) -> int:
    """Resolve site_links targets to actual feed URLs (Atom / RSS)."""
    import httpx
    from .discovery import youtube as yt

    db.init_db()

    clauses = ["resolve_status IS NULL OR resolve_status = 'error'"] if not args.redo else ["1=1"]
    params: list = []
    if args.kind:
        clauses.append(f"kind IN ({','.join('?' for _ in args.kind)})")
        params.extend(args.kind)
    if args.min_source_count and not args.redo:
        clauses.append("source_count >= ?")
        params.append(int(args.min_source_count))
    sql = (
        "SELECT id, kind, target, host, domain, source_count "
        f"FROM site_links WHERE {' AND '.join(clauses)} "
        "ORDER BY source_count DESC, domain, id"
    )
    if args.limit:
        sql += f" LIMIT {int(args.limit)}"

    with db.connect() as conn:
        rows = list(conn.execute(sql, params))

    if not rows:
        print("No site_links rows to resolve.")
        return 0

    print(f"Resolving {len(rows)} site_links rows…")
    stats = {"ok": 0, "unresolvable": 0, "error": 0, "skipped": 0}
    client = httpx.Client(follow_redirects=True)
    try:
        with db.connect() as conn:
            for r in rows:
                kind = r["kind"]
                target = r["target"]
                host = (r["host"] or "").lower()
                status = "skipped"
                feed_url: Optional[str] = None
                error: Optional[str] = None

                if kind == "youtube":
                    try:
                        cid = yt.resolve_channel_id(target)
                    except Exception as exc:
                        status, error = "error", f"resolve_channel_id: {exc}"
                    else:
                        if cid:
                            status, feed_url = "ok", yt.build_feed_url(cid)
                        else:
                            status, error = "unresolvable", "youtube: no channel id"

                elif kind == "podcast":
                    if "podcasts.apple.com" in host or host.endswith("apple.com"):
                        status, result = _resolve_apple_podcast(target, client)
                        if status == "ok":
                            feed_url = result
                        else:
                            error = result
                    elif "spotify.com" in host or "open.spotify.com" in host:
                        status, error = "unresolvable", "spotify: no public rss"
                    elif host.endswith("podbean.com") or host.endswith("buzzsprout.com"):
                        # Episode-page links don't give us a feed. Feed URL
                        # is usually the host root — but without confirmation
                        # we'd fabricate. Mark unresolvable so the user can
                        # review; cheap to revisit.
                        status, error = "unresolvable", f"{host}: episode page, no direct feed url"
                    else:
                        status, error = "unresolvable", f"unknown podcast host: {host}"

                elif kind == "rss":
                    t_low = target.lower()
                    if any(t_low.endswith(ext) for ext in _RSS_FALSE_POSITIVE_EXTENSIONS):
                        status, error = "skipped", "false_positive: image extension"
                    elif any(bad in host for bad in _RSS_FALSE_POSITIVE_HOSTS):
                        status, error = "skipped", f"false_positive host: {host}"
                    else:
                        status, feed_url = "ok", target

                else:
                    status, error = "skipped", f"unknown kind: {kind}"

                conn.execute(
                    """UPDATE site_links SET
                         resolved_feed_url = ?,
                         resolved_at = datetime('now'),
                         resolve_status = ?,
                         resolve_error = ?
                       WHERE id = ?""",
                    (feed_url, status, error, r["id"]),
                )
                stats[status] = stats.get(status, 0) + 1
                if args.verbose:
                    marker = "OK" if status == "ok" else status.upper()
                    detail = feed_url or error or ""
                    print(f"  {marker:13s} [{kind:7s}] {r['domain']:30s} -> {detail[:80]}")
            conn.commit()
    finally:
        client.close()

    print()
    print(f"resolved ok={stats.get('ok',0)} unresolvable={stats.get('unresolvable',0)} "
          f"error={stats.get('error',0)} skipped={stats.get('skipped',0)}")
    return 0


def _cmd_ingest_site_feeds(args: argparse.Namespace) -> int:
    """Fetch resolved site_links feeds, parse, and upsert sermons."""
    from .ingest import rss
    from .extract import bible, themes, title as title_parse

    db.init_db()
    clauses = ["resolve_status = 'ok'", "resolved_feed_url IS NOT NULL", "church_id IS NOT NULL"]
    params: list = []
    if args.kind:
        clauses.append(f"kind IN ({','.join('?' for _ in args.kind)})")
        params.extend(args.kind)
    else:
        # YouTube's /feeds/videos.xml Atom endpoint is dead site-wide (all
        # channel IDs 404). ingest-site-youtube handles that path via
        # yt-dlp. Skip kind='youtube' here so we don't waste HTTP calls
        # and don't prematurely tag those rows status='imported'.
        clauses.append("kind != 'youtube'")
    sql = (
        "SELECT id, church_id, kind, domain, resolved_feed_url, source_count "
        f"FROM site_links WHERE {' AND '.join(clauses)} "
        "ORDER BY source_count DESC, domain, id"
    )
    if args.limit:
        sql += f" LIMIT {int(args.limit)}"

    with db.connect() as conn:
        rows = list(conn.execute(sql, params))
    if not rows:
        print("No resolved site_links rows to ingest.")
        return 0

    print(f"Ingesting {len(rows)} resolved feeds…")
    totals = {"feeds_ok": 0, "feeds_empty": 0, "feeds_error": 0,
              "sermons_added": 0, "sermons_dup": 0}
    with db.connect() as conn:
        for r in rows:
            feed_url = r["resolved_feed_url"]
            church_id = r["church_id"]
            fetch = rss.fetch_feed(feed_url)
            if fetch.body is None:
                totals["feeds_error"] += 1
                conn.execute(
                    "UPDATE site_links SET status = 'imported', notes = ? WHERE id = ?",
                    (f"fetch_error: {fetch.error or fetch.status_code}", r["id"]),
                )
                if args.verbose:
                    print(f"  ERR  {r['domain']:30s} [{r['kind']}] {fetch.error or fetch.status_code}")
                continue
            try:
                parsed_sermons = list(rss.parse_feed_source(fetch.body, feed_url=feed_url))
            except Exception as exc:
                totals["feeds_error"] += 1
                conn.execute(
                    "UPDATE site_links SET status = 'imported', notes = ? WHERE id = ?",
                    (f"parse_error: {exc}", r["id"]),
                )
                if args.verbose:
                    print(f"  PARSE {r['domain']:30s} [{r['kind']}] {exc}")
                continue
            if not parsed_sermons:
                totals["feeds_empty"] += 1
                conn.execute(
                    "UPDATE site_links SET status = 'imported', notes = ? WHERE id = ?",
                    ("empty_feed", r["id"]),
                )
                if args.verbose:
                    print(f"  EMPTY {r['domain']:30s} [{r['kind']}]")
                continue

            feed_added = feed_dup = 0
            for parsed in parsed_sermons:
                title_info = title_parse.parse_title(parsed.title)
                sermon_row = {
                    "church_id": church_id,
                    "title": parsed.title,
                    "author": parsed.author,
                    "preacher": parsed.preacher or title_info.preacher,
                    "summary": parsed.summary,
                    "sermon_date": parsed.sermon_date.isoformat() if parsed.sermon_date else None,
                    "published_at": parsed.published_at.isoformat() if parsed.published_at else None,
                    "audio_url": parsed.audio_url,
                    "duration_seconds": parsed.duration_seconds,
                    "guid": parsed.guid,
                    "source_link": parsed.source_link,
                    "series_name": parsed.series_name or title_info.series_name,
                    "episode_number": parsed.episode_number or title_info.episode_number,
                    "image_url": parsed.image_url,
                    "keywords": parsed.keywords,
                    "transcript_url": parsed.transcript_url,
                }
                try:
                    with db.transaction(conn):
                        sermon_id = db.insert_sermon(conn, sermon_row)
                        if sermon_id is None:
                            feed_dup += 1
                            continue
                        feed_added += 1
                        body = (parsed.summary or "") + "\n" + parsed.title
                        refs = [
                            {"book": x.book, "chapter": x.chapter,
                             "verse_start": x.verse_start, "verse_end": x.verse_end,
                             "reference_text": x.reference_text, "confidence": x.confidence}
                            for x in bible.extract(body)
                        ]
                        db.insert_bible_refs(conn, sermon_id, refs)
                        theme_rows = [
                            {"theme": t.theme, "confidence": t.confidence}
                            for t in themes.extract(body)
                        ]
                        db.insert_themes(conn, sermon_id, theme_rows)
                except Exception as exc:
                    logging.warning("sermon insert failed for %s: %s", parsed.title, exc)

            totals["feeds_ok"] += 1
            totals["sermons_added"] += feed_added
            totals["sermons_dup"] += feed_dup
            conn.execute(
                "UPDATE site_links SET status = 'imported', notes = ? WHERE id = ?",
                (f"sermons_added={feed_added} dup={feed_dup}", r["id"]),
            )
            if args.verbose:
                print(f"  OK   {r['domain']:30s} [{r['kind']:7s}] added={feed_added} dup={feed_dup}")
            conn.commit()

    print()
    print("feeds: ok={feeds_ok} empty={feeds_empty} error={feeds_error}".format(**totals))
    print("sermons: added={sermons_added} duplicate_guid={sermons_dup}".format(**totals))
    return 0


def _cmd_ingest_site_youtube(args: argparse.Namespace) -> int:
    """Enumerate YouTube channels from site_links via yt-dlp, upsert sermons."""
    from .ingest import youtube_channel as yt_ch
    from .extract import bible, themes

    db.init_db()
    # Pick YouTube rows that resolved OK and aren't already imported.
    clauses = [
        "kind = 'youtube'",
        "resolve_status = 'ok'",
        "church_id IS NOT NULL",
    ]
    if not args.redo:
        clauses.append("(status IS NULL OR status != 'imported')")
    if args.min_source_count:
        clauses.append("source_count >= ?")
    params: list = []
    if args.min_source_count:
        params.append(int(args.min_source_count))

    sql = (
        "SELECT id, church_id, domain, target, source_count "
        f"FROM site_links WHERE {' AND '.join(clauses)} "
        "ORDER BY source_count DESC, domain, id"
    )
    if args.limit:
        sql += f" LIMIT {int(args.limit)}"

    with db.connect() as conn:
        rows = list(conn.execute(sql, params))
    if not rows:
        print("No YouTube site_links rows to ingest.")
        return 0

    print(f"Enumerating {len(rows)} YouTube channels via yt-dlp (max_items={args.max_items})…")
    totals = {"channels_ok": 0, "channels_empty": 0, "channels_error": 0,
              "sermons_added": 0, "sermons_dup": 0}
    with db.connect() as conn:
        for r in rows:
            # Prefer the channel URL that was found in the crawl so yt-dlp
            # gets a /channel/UC or /@handle URL rather than a deep-link
            # watch URL (which would enumerate the single video only).
            channel_url = r["target"]
            try:
                videos = yt_ch.enumerate_channel_videos(
                    channel_url, max_items=args.max_items,
                )
            except Exception as exc:
                logging.warning("enumerate failed %s: %s", channel_url, exc)
                totals["channels_error"] += 1
                conn.execute(
                    "UPDATE site_links SET status='imported', notes=? WHERE id=?",
                    (f"yt_enumerate_error: {exc}", r["id"]),
                )
                continue

            if not videos:
                totals["channels_empty"] += 1
                conn.execute(
                    "UPDATE site_links SET status='imported', notes=? WHERE id=?",
                    ("yt_channel_empty_or_404", r["id"]),
                )
                if args.verbose:
                    print(f"  EMPTY {r['domain']:30s} {channel_url}")
                continue

            added = dup = enriched = 0
            for v in videos:
                sermon_row = yt_ch.video_to_sermon_row(v, church_id=r["church_id"])
                try:
                    with db.transaction(conn):
                        sid = db.insert_sermon(conn, sermon_row)
                        if sid is None:
                            dup += 1
                            continue
                        added += 1
                        # Flat channel enumeration doesn't return upload_date
                        # (yt-dlp limitation). If enrichment is enabled,
                        # hit the android-client endpoint per newly-inserted
                        # video to fill sermon_date / published_at /
                        # duration_seconds.
                        if args.enrich_dates and not sermon_row.get("sermon_date"):
                            meta = yt_ch.fetch_video_metadata(v.webpage_url)
                            if meta and (meta.upload_date or meta.duration_seconds):
                                conn.execute(
                                    """UPDATE sermons SET
                                         sermon_date = COALESCE(?, sermon_date),
                                         published_at = COALESCE(?, published_at),
                                         duration_seconds = COALESCE(?, duration_seconds)
                                       WHERE id = ?""",
                                    (
                                        meta.upload_date,
                                        meta.published_at or (
                                            meta.upload_date + "T00:00:00Z"
                                            if meta.upload_date else None
                                        ),
                                        meta.duration_seconds,
                                        sid,
                                    ),
                                )
                                enriched += 1
                        body = (sermon_row.get("summary") or "") + "\n" + sermon_row["title"]
                        refs = [
                            {"book": x.book, "chapter": x.chapter,
                             "verse_start": x.verse_start, "verse_end": x.verse_end,
                             "reference_text": x.reference_text, "confidence": x.confidence}
                            for x in bible.extract(body)
                        ]
                        db.insert_bible_refs(conn, sid, refs)
                        theme_rows = [
                            {"theme": t.theme, "confidence": t.confidence}
                            for t in themes.extract(body)
                        ]
                        db.insert_themes(conn, sid, theme_rows)
                except Exception as exc:
                    logging.warning("insert sermon failed %s: %s", v.title, exc)

            totals["channels_ok"] += 1
            totals["sermons_added"] += added
            totals["sermons_dup"] += dup
            totals["enriched"] = totals.get("enriched", 0) + enriched
            conn.execute(
                "UPDATE site_links SET status='imported', notes=? WHERE id=?",
                (f"yt_sermons_added={added} dup={dup} enumerated={len(videos)} enriched={enriched}", r["id"]),
            )
            conn.commit()
            if args.verbose:
                print(f"  OK   {r['domain']:30s} videos={len(videos):3d} added={added} dup={dup} enriched={enriched}")

    print()
    print("channels: ok={channels_ok} empty={channels_empty} error={channels_error}".format(**totals))
    print("sermons:  added={sermons_added} duplicate_guid={sermons_dup} date_enriched={enriched}".format(**totals))
    return 0


def _cmd_backfill_youtube_dates(args: argparse.Namespace) -> int:
    """Fill sermon_date / duration_seconds for existing YouTube sermons."""
    from .ingest import youtube_channel as yt_ch

    db.init_db()
    sql = (
        "SELECT id, source_link, title FROM sermons "
        "WHERE guid LIKE 'yt:%' "
        "  AND source_link IS NOT NULL "
        "  AND sermon_date IS NULL "
        "ORDER BY id DESC"
    )
    if args.limit:
        sql += f" LIMIT {int(args.limit)}"

    with db.connect() as conn:
        rows = list(conn.execute(sql))
    if not rows:
        print("No YouTube sermons missing sermon_date.")
        return 0

    print(f"Backfilling dates for {len(rows)} YouTube sermons via yt-dlp android client…")
    ok = fail = 0
    with db.connect() as conn:
        for r in rows:
            meta = yt_ch.fetch_video_metadata(r["source_link"])
            if not meta or not meta.upload_date:
                fail += 1
                if args.verbose:
                    print(f"  FAIL  #{r['id']:>6d}  {r['source_link']}")
                continue
            conn.execute(
                """UPDATE sermons SET
                     sermon_date = ?,
                     published_at = COALESCE(?, published_at),
                     duration_seconds = COALESCE(?, duration_seconds)
                   WHERE id = ?""",
                (
                    meta.upload_date,
                    meta.published_at or (meta.upload_date + "T00:00:00Z"),
                    meta.duration_seconds,
                    r["id"],
                ),
            )
            ok += 1
            if args.verbose:
                print(f"  OK    #{r['id']:>6d}  {meta.upload_date}  {r['title'][:55]}")
            if ok % 25 == 0:
                conn.commit()
        conn.commit()

    print(f"\nbackfilled ok={ok} fail={fail}")
    return 0


def _cmd_run_pipeline(args: argparse.Namespace) -> int:
    """Run the full crawl -> extract -> ingest chain as subprocesses.

    Subprocess-per-step keeps logs separable and fail-fast: on any
    non-zero exit we abort the chain and return that code. Each step has
    its own well-tested CLI; this command is just the orchestrator.
    """
    import subprocess

    def _run(label: str, argv: list[str]) -> int:
        print(f"\n===== [{label}] $ {' '.join(argv)}")
        result = subprocess.run(argv)
        if result.returncode != 0:
            print(f"\n[{label}] failed with exit {result.returncode}", file=sys.stderr)
        return result.returncode

    python = sys.executable
    base = [python, "-u", "-m", "church_data", "-v"]

    if not args.skip_crawl:
        crawl_argv = base + [
            "crawl-focused",
            "--limit", str(args.limit),
            "--concurrency", str(args.concurrency),
            "--per-site-concurrency", str(args.per_site_concurrency),
            "--site-timeout", str(args.site_timeout),
            "--page-timeout", str(args.page_timeout),
            "--keep-raw",
        ]
        for token in args.name_contains:
            crawl_argv += ["--name-contains", token]
        rc = _run("crawl", crawl_argv)
        if rc != 0:
            return rc

    steps: list[tuple[str, list[str]]] = [
        ("extract", ["extract-sites"]),
        ("ingest-links", ["ingest-site-links"]),
        ("resolve-feeds", [
            "resolve-site-feeds",
            "--min-source-count", str(args.min_source_count),
        ]),
        ("ingest-feeds", ["ingest-site-feeds"]),
    ]
    if not args.skip_youtube:
        steps.append(("ingest-youtube", [
            "ingest-site-youtube",
            "--min-source-count", str(args.min_source_count),
            "--max-items", str(args.yt_max_items),
        ]))
    if args.fetch_transcripts:
        steps.append(("fetch-transcripts", [
            "fetch-transcripts", "--limit", str(args.transcript_limit),
        ]))

    for label, subcmd in steps:
        rc = _run(label, base + subcmd)
        if rc != 0:
            return rc

    # Post-ingest summary.
    with db.connect() as conn:
        s_count = conn.execute("SELECT COUNT(*) FROM sermons").fetchone()[0]
        ref_count = conn.execute("SELECT COUNT(*) FROM bible_references").fetchone()[0]
        theme_count = conn.execute("SELECT COUNT(*) FROM themes").fetchone()[0]
        recent = conn.execute(
            "SELECT COUNT(*) FROM sermons WHERE created_at >= datetime('now', '-1 hour')"
        ).fetchone()[0]
    print(f"\n===== pipeline complete")
    print(f"sermons total={s_count} (added_this_run~{recent})  "
          f"bible_refs={ref_count}  themes={theme_count}")
    return 0


def _cmd_load_cross_refs(args: argparse.Namespace) -> int:
    """Load OpenBible.info verse-to-verse cross-references."""
    from .discovery import cross_refs

    db.init_db()
    if args.path:
        path = Path(args.path)
        if not path.exists():
            print(f"File not found: {path}", file=sys.stderr)
            return 1
    else:
        path = config.DATA_DIR / "openbible" / "cross_references.tsv"
        if not path.exists() or args.refresh:
            cross_refs.download(path)

    with db.connect() as conn:
        stats = cross_refs.load_cross_refs(conn, path, dry_run=args.dry_run)

    print(
        f"rows_read={stats.rows_read} "
        f"rows_written={stats.rows_written} "
        f"skipped_unknown_book={stats.rows_skipped_unknown_book} "
        f"skipped_malformed={stats.rows_skipped_malformed}"
        + (" [dry-run]" if args.dry_run else "")
    )
    return 0


def _cmd_load_rcl(args: argparse.Namespace) -> int:
    """Load Vanderbilt RCL readings into rcl_readings."""
    from .discovery import rcl

    db.init_db()
    if args.path:
        path = Path(args.path)
        if not path.exists():
            print(f"File not found: {path}", file=sys.stderr)
            return 1
    else:
        if not args.year:
            print(
                "Either --path PATH or --year YYYY-YY is required", file=sys.stderr,
            )
            return 1
        season = args.season or "all"
        filename = f"{args.year}_{args.cycle.upper()}_{season}.csv"
        path = config.DATA_DIR / "rcl" / filename
        if not path.exists() or args.refresh:
            rcl.download(path, year=args.year, season=season)

    with db.connect() as conn:
        stats = rcl.load_rcl_csv(
            conn, path,
            cycle_year=args.cycle,
            season=args.season,
            dry_run=args.dry_run,
        )

    print(
        f"rows_read={stats.rows_read} "
        f"readings_parsed={stats.readings_parsed} "
        f"readings_written={stats.readings_written} "
        f"unparseable={stats.readings_unparseable} "
        f"skipped_no_day={stats.rows_skipped_no_day}"
        + (" [dry-run]" if args.dry_run else "")
    )
    return 0


def _cmd_load_isbe(args: argparse.Namespace) -> int:
    """Load ISBE 1915 encyclopedia entries + scripture refs."""
    from .discovery import isbe

    db.init_db()
    entries: list[isbe.IsbeEntry]
    if args.path:
        path = Path(args.path)
        if not path.exists():
            print(f"File not found: {path}", file=sys.stderr)
            return 1
        if path.is_dir():
            entries = list(isbe.parse_entries_from_dir(path))
        elif path.suffix.lower() == ".json":
            entries = isbe.load_json_cache(path)
        else:
            html = path.read_text(encoding="utf-8", errors="replace")
            entries = isbe.parse_html_entries(html)
    else:
        # Live CCEL fetch into data/isbe/html/ then parse.
        cache_dir = config.DATA_DIR / "isbe" / "html"
        json_cache = config.DATA_DIR / "isbe" / "isbe_1915.json"
        if args.refresh or not json_cache.exists():
            isbe.fetch_ccel(cache_dir, limit=args.limit_fetch)
            isbe.build_cache_from_html(cache_dir, json_cache)
            # Write licence note once.
            licence = config.DATA_DIR / "isbe" / "LICENCE.txt"
            if not licence.exists():
                licence.write_text(
                    "International Standard Bible Encyclopedia (1915)\n"
                    "Source: Christian Classics Ethereal Library\n"
                    "  https://www.ccel.org/ccel/isbe\n"
                    "Status: Public domain.\n",
                    encoding="utf-8",
                )
        entries = isbe.load_json_cache(json_cache)

    with db.connect() as conn:
        stats = isbe.load_isbe(conn, entries, dry_run=args.dry_run)

    print(
        f"entries_read={stats.entries_read} "
        f"entries_written={stats.entries_written} "
        f"refs_written={stats.refs_written} "
        f"skipped_empty={stats.entries_skipped_empty}"
        + (" [dry-run]" if args.dry_run else "")
    )
    return 0


def _cmd_yt_stats(args: argparse.Namespace) -> int:
    """Refresh YouTube channel engagement stats for churches with a YT feed."""
    from .discovery import youtube as yt

    db.init_db()
    with db.connect() as conn:
        plan = db.get_youtube_channels_for_stats(
            conn,
            since_hours=args.since_hours,
            limit=args.limit,
            church_id=args.church_id,
            channel_id=args.channel_id,
        )

    print(
        f"yt-stats plan: {len(plan)} channels  "
        f"since_hours={args.since_hours} limit={args.limit or '-'}"
    )
    if args.dry_run:
        for row in plan[:30]:
            last = row["last_fetched_at"] or "never"
            print(
                f"  #{row['church_id']:>5}  {row['name'][:45]:<45}  "
                f"{row['channel_id']}  last={last}"
            )
        if len(plan) > 30:
            print(f"  ... and {len(plan) - 30} more")
        return 0
    if not plan:
        print("Nothing to refresh.")
        return 0

    if not config.YOUTUBE_API_KEY:
        print(
            "YouTube API key not set. Export YOUTUBE_API_KEY "
            "or CHURCH_DATA_YOUTUBE_API_KEY.",
            file=sys.stderr,
        )
        return 1

    church_by_channel = {row["channel_id"]: row["church_id"] for row in plan}
    channel_ids = list(church_by_channel)

    try:
        stats = yt.fetch_channel_stats(channel_ids, api_key=config.YOUTUBE_API_KEY)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    inserted = missing = 0
    with db.connect() as conn:
        for cid in channel_ids:
            snap = stats.get(cid)
            if snap is None:
                missing += 1
                continue
            row = snap.to_row()
            row["church_id"] = church_by_channel.get(cid)
            if db.insert_youtube_channel_stats(conn, row) is not None:
                inserted += 1
        conn.commit()

    print(
        f"attempted={len(channel_ids)} "
        f"inserted={inserted} "
        f"missing_from_api={missing}"
    )
    return 0


def _cmd_fetch_transcripts(args: argparse.Namespace) -> int:
    """Download YouTube transcripts for sermons via yt-dlp (no video)."""
    import tempfile
    import time
    from pathlib import Path as _Path

    from .ingest import youtube_transcript as yt_tx

    db.init_db()
    with db.connect() as conn:
        plan = db.get_sermons_needing_transcripts(
            conn,
            church_id=args.church_id,
            limit=args.limit,
            force=args.force,
        )

    print(
        f"fetch-transcripts plan: {len(plan)} sermons  "
        f"force={args.force} limit={args.limit or '-'} sleep={args.sleep:.1f}s"
    )
    if args.dry_run:
        for row in plan[:30]:
            url = row["source_link"] or row["audio_url"] or ""
            print(
                f"  #{row['id']:>6}  {row['title'][:50]:<50}  {url[:70]}"
            )
        if len(plan) > 30:
            print(f"  ... and {len(plan) - 30} more")
        return 0
    if not plan:
        print("Nothing to fetch.")
        return 0

    # Re-use one working directory across the batch so we pay the mkdtemp
    # cost once. Files get cleaned up at the end.
    tmp_root = _Path(tempfile.mkdtemp(prefix="yt_subs_batch_"))
    success = no_caps = unavailable = errors = 0
    try:
        with db.connect() as conn:
            for idx, row in enumerate(plan):
                url = row["source_link"] or row["audio_url"]
                if not url:
                    errors += 1
                    continue
                per_dir = tmp_root / str(row["id"])
                per_dir.mkdir(parents=True, exist_ok=True)
                result = yt_tx.fetch_transcript(url, tmp_dir=per_dir)
                db.upsert_sermon_transcript(
                    conn, yt_tx.result_to_db_row(row["id"], result),
                )
                if result.status == "success":
                    success += 1
                elif result.status == "no_captions":
                    no_caps += 1
                elif result.status == "unavailable":
                    unavailable += 1
                else:
                    errors += 1
                short_err = (result.error_detail or "")[:60]
                print(
                    f"  #{row['id']:>6} [{result.status:<11}] "
                    f"lang={result.language or '-':<7} "
                    f"src={result.source or '-':<14} "
                    f"{short_err}"
                )
                if idx % 10 == 9:
                    conn.commit()
                if idx < len(plan) - 1 and args.sleep > 0:
                    time.sleep(args.sleep)
            conn.commit()
    finally:
        import shutil as _shutil
        _shutil.rmtree(tmp_root, ignore_errors=True)

    print(
        f"success={success} no_captions={no_caps} "
        f"unavailable={unavailable} errors={errors}"
    )
    return 0 if errors == 0 else 2


def _cmd_dashboard(args: argparse.Namespace) -> int:
    """Exec `streamlit run` against the dashboard app."""
    import os
    import shutil

    app_path = Path(__file__).parent / "dashboard" / "app.py"
    streamlit = shutil.which("streamlit")
    if not streamlit:
        print("streamlit is not installed. Run `pip install streamlit`.", file=sys.stderr)
        return 1
    os.execvp(streamlit, [streamlit, "run", str(app_path)])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="church-data", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="Create the SQLite schema")
    p.set_defaults(func=_cmd_init_db)

    p = sub.add_parser("seed", help="Load churches from data/seeds/feeds.yml")
    p.add_argument("--feeds", help="Path to feeds YAML (defaults to data/seeds/feeds.yml)")
    p.set_defaults(func=_cmd_seed)

    p = sub.add_parser(
        "ingest",
        help="Fetch feeds and extract sermon metadata (delta by default)",
    )
    p.add_argument("--geocode", action="store_true",
                   help="Also geocode churches missing lat/lon")
    p.add_argument("--full", action="store_true",
                   help="Include all feed_types (default: australian_church only)")
    p.add_argument("--feed-type",
                   help="Comma-separated feed types to include (overrides default)")
    p.add_argument("--church-id", type=int,
                   help="Target a single church by id")
    p.add_argument("--skip-recent-hours", type=float, default=6.0,
                   help="Skip feeds successfully fetched within this many hours (default 6)")
    p.add_argument("--force", action="store_true",
                   help="Ignore last_fetched_at (fetch everything that matches filter)")
    p.add_argument("--never-fetched", action="store_true",
                   help="Only churches where last_fetched_at IS NULL")
    p.add_argument("--stale-only", action="store_true",
                   help="Only feeds where last_fetched_status != 'success'")
    p.add_argument("--limit", type=int,
                   help="Cap the number of feeds processed")
    p.add_argument("--dry-run", action="store_true",
                   help="Show the ingest plan without fetching")
    p.set_defaults(func=_cmd_ingest)

    p = sub.add_parser("log", help="Show per-feed ingest results from the most recent (or specified) run")
    p.add_argument("--run-id", type=int, help="Specific run ID (defaults to latest ingest)")
    p.add_argument("--status", help="Filter by status (success, parse_error, empty, no_new, error)")
    p.set_defaults(func=_cmd_log)

    p = sub.add_parser("find-feeds", help="Search iTunes and curated lists for Australian church feeds")
    p.add_argument("--dry-run", action="store_true", help="Print found feeds without saving")
    p.set_defaults(func=_cmd_find_feeds)

    p = sub.add_parser("discover", help="Scrape directories and validate new feeds")
    p.add_argument("--dry-run", action="store_true", help="Print candidates without writing")
    p.set_defaults(func=_cmd_discover)

    p = sub.add_parser(
        "crawl-directory",
        help="Crawl a denomination directory URL and discover church podcast feeds",
    )
    p.add_argument("--url", required=True, help="Directory page URL")
    p.add_argument("--denomination", required=True, help="Denomination name (e.g. Anglican)")
    p.add_argument("--state", help="Australian state (e.g. NSW, VIC)")
    p.add_argument("--max-pages", type=int, default=20, help="Max pages to follow (default 20)")
    p.add_argument("--no-resume", action="store_true", help="Re-process all URLs")
    p.add_argument("--dry-run", action="store_true", help="Print discovered URLs without writing")
    p.add_argument("--no-sitemap", action="store_true",
                   help="Skip the sitemap.xml supplementary pass")
    p.set_defaults(func=_cmd_crawl_directory)

    p = sub.add_parser(
        "crawl-all",
        help="Crawl all directories listed in denominations.yml",
    )
    p.add_argument("--denomination", help="Filter to a single denomination")
    p.add_argument("--state", help="Filter to a single state")
    p.add_argument("--max-pages", type=int, default=20, help="Max pages per directory")
    p.add_argument("--no-resume", action="store_true", help="Re-process all URLs")
    p.add_argument("--dry-run", action="store_true", help="Print without writing")
    p.add_argument("--no-sitemap", action="store_true",
                   help="Skip the sitemap.xml supplementary pass")
    p.set_defaults(func=_cmd_crawl_all)

    p = sub.add_parser("dedup", help="Find and merge duplicate church records")
    p.add_argument("--dry-run", action="store_true", help="Show duplicates without merging")
    p.add_argument("--threshold", type=float, default=0.92, help="Name similarity threshold (0-1, default 0.92)")
    p.set_defaults(func=_cmd_dedup)

    p = sub.add_parser(
        "backfill-feeds",
        help="For churches with a website but no RSS feed, probe website/YouTube/Podbean",
    )
    p.add_argument("--source", default="all",
                   choices=("website", "youtube", "podbean", "all"),
                   help="Backfill source to use (default: all)")
    p.add_argument("--state", help="Only target churches in one AU state")
    p.add_argument("--feed-type", default="metadata_only",
                   help="Target rows with this feed_type (default metadata_only)")
    p.add_argument("--limit", type=int, help="Cap the number of rows processed")
    p.add_argument("--enable-yt-search", action="store_true",
                   help="Allow YouTube search scraping (otherwise skipped unless "
                        "env ENABLE_YT_SEARCH=1 is set)")
    p.add_argument("--podbean-pages", type=int, default=5,
                   help="Max category pages to fetch from Podbean (default 5)")
    p.add_argument("--workers", type=int, default=4,
                   help="Parallel probe workers (default 4)")
    p.add_argument("--site-timeout", type=float, default=90.0,
                   help="Per-site wall-clock timeout in seconds (default 90)")
    p.add_argument("--dry-run", action="store_true",
                   help="Print without updating the database")
    p.set_defaults(func=_cmd_backfill_feeds)

    p = sub.add_parser(
        "import-registry",
        help="Bulk-import churches from ACNC register CSV or OSM Overpass",
    )
    p.add_argument("--source", required=True, choices=("acnc", "osm"),
                   help="Registry to import from")
    p.add_argument("--csv", help="Path to ACNC register CSV (required for --source acnc)")
    p.add_argument("--state", help="Only import a single AU state (NSW/VIC/...)")
    p.add_argument("--limit", type=int, help="Cap the number of rows imported")
    p.add_argument("--discover-feeds", action="store_true",
                   help="After import, probe each row's website for an RSS feed "
                        "and promote to feed_type='australian_church' on success")
    p.add_argument("--dry-run", action="store_true",
                   help="Print counts without writing to the database")
    p.set_defaults(func=_cmd_import_registry)

    p = sub.add_parser(
        "import-ais",
        help="Load ACNC Annual Information Statement (AIS) CSV into acnc_ais",
    )
    p.add_argument("--csv", required=True,
                   help="Path to an ACNC AIS CSV (from data.gov.au)")
    p.add_argument("--year", type=int,
                   help="AIS reporting year (overrides any year column in the file)")
    p.add_argument("--religious-only", action="store_true",
                   help="Only load rows whose ABN matches a church already in the DB")
    p.add_argument("--dry-run", action="store_true",
                   help="Parse and count without writing")
    p.set_defaults(func=_cmd_import_ais)

    p = sub.add_parser(
        "import-ais-programs",
        help="Load ACNC AIS programs companion CSV into acnc_ais_programs",
    )
    p.add_argument("--csv", required=True,
                   help="Path to an ACNC AIS programs CSV (from data.gov.au)")
    p.add_argument("--year", type=int, required=True,
                   help="AIS reporting year (programs CSV has no year column)")
    p.add_argument("--religious-only", action="store_true",
                   help="Only load rows whose ABN matches a church in the DB")
    p.add_argument("--dry-run", action="store_true",
                   help="Parse and count without writing")
    p.set_defaults(func=_cmd_import_ais_programs)

    p = sub.add_parser(
        "import-abs",
        help="Load ABS Census DataPack CSVs (religion, language, POA→SA2 concordance)",
    )
    p.add_argument("--table", required=True,
                   choices=("religion", "language", "concordance"),
                   help="Which ABS dataset to load")
    p.add_argument("--csv", required=True,
                   help="Path to the DataPack CSV (e.g. 2021Census_G14_AUST_POA.csv)")
    p.add_argument("--geography", default="POA",
                   choices=("POA", "SA2", "SA1", "LGA", "SA3", "SA4", "STE"),
                   help="Geography level of the CSV (ignored for concordance)")
    p.add_argument("--dry-run", action="store_true",
                   help="Parse and count without writing")
    p.set_defaults(func=_cmd_import_abs)

    p = sub.add_parser(
        "triage-unknown",
        help="Classify churches with feed_type='unknown' using heuristics",
    )
    p.add_argument("--revalidate", action="store_true",
                   help="Re-fetch each feed to classify from entry titles (slower)")
    p.add_argument("--limit", type=int, help="Cap the number of rows processed")
    p.add_argument("--dry-run", action="store_true",
                   help="Print counts without updating the database")
    p.set_defaults(func=_cmd_triage_unknown)

    p = sub.add_parser(
        "crawl-sites",
        help=(
            "Crawl church websites into clean Markdown via crawl4ai "
            "(delta-aware; stores state in site_crawls)."
        ),
        description=(
            "Iterates every distinct church website and produces clean "
            "Markdown under --out. Reruns are delta: sites crawled within "
            "--stale-days are skipped. Requires the [crawl] extra: "
            "`uv pip install -e '.[crawl]' && python -m patchright install chromium`."
        ),
    )
    p.add_argument("--state", help="Only target churches in one AU state (e.g. NSW)")
    p.add_argument("--denomination", help="Only target churches in one denomination")
    p.add_argument("--website", action="append", default=[],
                   help="Target specific website(s); repeatable. Bypasses staleness gate.")
    p.add_argument("--limit", type=int, help="Cap the number of sites processed")
    p.add_argument("--stale-days", type=int, default=30,
                   help="Re-crawl sites whose last_crawled_at is older than this (default 30)")
    p.add_argument("--retry-errors", action="store_true",
                   help="Also retry sites whose previous status was error/partial")
    p.add_argument("--concurrency", type=int, default=3,
                   help="Parallel site crawls (default 3; each uses a Chromium tab)")
    p.add_argument("--site-timeout", type=float, default=900.0,
                   help="Hard wall-clock timeout per site in seconds (default 900)")
    p.add_argument("--page-timeout", type=int, default=60,
                   help="Per-page navigation timeout passed to crawl4ai (default 60)")
    p.add_argument("--depth", type=int, default=2,
                   help="Link-discovery depth when no sitemap.xml (default 2)")
    p.add_argument("--per-site-concurrency", type=int, default=5,
                   help="Parallel page fetches within a single site, passed to "
                        "crawl4ai's MemoryAdaptiveDispatcher (default 5)")
    p.add_argument("--memory-threshold", type=float, default=70.0,
                   help="Memory percent ceiling for the dispatcher; pauses new "
                        "page fetches when RSS crosses this (default 70)")
    p.add_argument("--out", default=str(config.DATA_DIR / "webs" / "raw"),
                   help="Crawl output root (default: data/webs/raw)")
    p.add_argument("--dry-run", action="store_true",
                   help="Show the crawl plan without launching a browser")
    p.set_defaults(func=_cmd_crawl_sites)

    p = sub.add_parser(
        "crawl-focused",
        help=(
            "Category-targeted crawl (sermons/beliefs/governance/staff/about). "
            "Much cheaper than crawl-sites: ~10-30 pages per site vs hundreds."
        ),
    )
    p.add_argument("--state", help="Only target churches in one AU state (e.g. NSW)")
    p.add_argument("--denomination", help="Only target churches in one denomination")
    p.add_argument("--website", action="append", default=[],
                   help="Target specific website(s); repeatable. Bypasses staleness gate.")
    p.add_argument("--name-contains", action="append", default=[],
                   metavar="TOKEN",
                   help="Only include churches whose name or website contains "
                        "TOKEN (case-insensitive). Repeatable; OR across tokens. "
                        "e.g. --name-contains church --name-contains parish")
    p.add_argument("--limit", type=int, help="Cap the number of sites processed")
    p.add_argument("--stale-days", type=int, default=30,
                   help="Re-crawl sites last crawled older than this (default 30)")
    p.add_argument("--retry-errors", action="store_true",
                   help="Retry sites whose previous status was error/partial")
    p.add_argument("--categories",
                   help="Comma-separated subset of: sermons,beliefs,governance,"
                        "staff,about. Default: all five.")
    p.add_argument("--concurrency", type=int, default=3,
                   help="Parallel sites in flight (default 3)")
    p.add_argument("--per-site-concurrency", type=int, default=5,
                   help="Parallel pages per site (MemoryAdaptiveDispatcher)")
    p.add_argument("--memory-threshold", type=float, default=70.0,
                   help="Memory percent cap for the dispatcher (default 70)")
    p.add_argument("--site-timeout", type=float, default=300.0,
                   help="Wall-clock timeout per site (default 300)")
    p.add_argument("--page-timeout", type=int, default=30,
                   help="Per-page navigation timeout (default 30)")
    p.add_argument("--skip-head-probe", action="store_true",
                   help="Skip HEAD-probing candidates before browser crawl")
    p.add_argument("--skip-dns-prescreen", action="store_true",
                   help="Skip the DNS pre-screen that drops NXDOMAIN sites")
    p.add_argument("--dns-prescreen-timeout", type=float, default=2.0,
                   help="Per-host DNS lookup timeout for pre-screen (default 2s)")
    p.add_argument("--keep-raw", action="store_true",
                   help="Also save raw rendered HTML as a sibling to each "
                        ".md file (e.g. sermons/{slug}.html next to .md)")
    p.add_argument("--out", default=str(config.DATA_DIR / "webs" / "raw"),
                   help="Crawl output root (default: data/webs/raw)")
    p.add_argument("--dry-run", action="store_true",
                   help="Show the crawl plan without launching a browser")
    p.set_defaults(func=_cmd_crawl_focused)

    p = sub.add_parser(
        "probe-dns",
        help="Resolve A/AAAA/MX/NS/TXT + www CNAME for church websites",
    )
    p.add_argument("--state", help="Only probe churches in one AU state")
    p.add_argument("--denomination", help="Only probe churches in one denomination")
    p.add_argument("--feed-type", help="Only probe churches with this feed_type")
    p.add_argument("--limit", type=int, help="Cap the number of websites")
    p.add_argument("--workers", type=int, default=16,
                   help="DNS resolver worker threads (default 16)")
    p.add_argument("--timeout", type=float, default=5.0,
                   help="Per-record-type lookup timeout seconds (default 5)")
    p.add_argument("--stale-days", type=int, default=30,
                   help="Re-probe sites whose probed_at is older than this")
    p.add_argument("--force", action="store_true",
                   help="Re-probe even if probed_at is recent")
    p.add_argument("--raw-out", default=str(config.DATA_DIR / "webs" / "raw"),
                   help="Where to write per-probe JSON snapshots "
                        "(default: data/webs/raw; one file per probe at "
                        "{raw-out}/{domain}/ping/{stamp}.json)")
    p.add_argument("--no-write-raw", action="store_true",
                   help="Skip writing per-probe snapshots to disk "
                        "(still writes to the site_dns DB table)")
    p.add_argument("--dry-run", action="store_true",
                   help="Show the probe plan without resolving")
    p.set_defaults(func=_cmd_probe_dns)

    p = sub.add_parser(
        "extract-sites",
        help=(
            "Post-process data/webs/{domain}/ into extracts/: strip nav, "
            "classify links (youtube/podcast/rss/social/email/phone/pdf), "
            "write summary + DB row per domain. Raw crawl output untouched."
        ),
    )
    p.add_argument("--root", default=str(config.DATA_DIR / "webs" / "raw"),
                   help="Crawl output root to read from (default: data/webs/raw)")
    p.add_argument("--out", default=str(config.DATA_DIR / "webs" / "processed"),
                   help="Processed output root to write to "
                        "(default: data/webs/processed)")
    p.add_argument("--domain", action="append", default=[],
                   help="Target specific domain(s); repeatable")
    p.add_argument("--limit", type=int, help="Cap number of domains processed")
    p.add_argument("--dry-run", action="store_true",
                   help="Print plan without writing extracts")
    p.set_defaults(func=_cmd_extract_sites)

    p = sub.add_parser(
        "ingest-site-links",
        help=(
            "Read processed/{domain}/{youtube,podcasts,feeds}.json and upsert "
            "into site_links for review. Dedups per (domain, kind, target); "
            "preserves status/notes set during curation."
        ),
    )
    p.add_argument("--root", default=str(config.DATA_DIR / "webs" / "processed"),
                   help="Processed root to read from (default: data/webs/processed)")
    p.add_argument("--domain", action="append", default=[],
                   help="Target specific domain(s); repeatable")
    p.add_argument("--verbose", "-V", action="store_true",
                   help="Print a per-domain row count")
    p.set_defaults(func=_cmd_ingest_site_links)

    p = sub.add_parser(
        "resolve-site-feeds",
        help=(
            "Resolve site_links targets into real feed URLs: YouTube -> Atom "
            "feed, Apple Podcasts -> iTunes lookup -> RSS feedUrl. Spotify is "
            "marked unresolvable (no public RSS). Writes resolved_feed_url "
            "back onto each row."
        ),
    )
    p.add_argument("--kind", action="append", default=[],
                   choices=["youtube", "podcast", "rss", "social"],
                   help="Restrict to one kind (repeatable)")
    p.add_argument("--min-source-count", type=int, default=2,
                   help="Only resolve URLs linked from >=N pages (default 2). "
                        "Set to 1 to include one-off shares.")
    p.add_argument("--limit", type=int, help="Cap rows processed")
    p.add_argument("--redo", action="store_true",
                   help="Re-resolve rows even if already resolved")
    p.add_argument("--verbose", "-V", action="store_true")
    p.set_defaults(func=_cmd_resolve_site_feeds)

    p = sub.add_parser(
        "ingest-site-feeds",
        help=(
            "Fetch every resolved_feed_url in site_links, parse, and upsert "
            "into the sermons table (plus bible_references and themes). "
            "Tags each row status='imported' with a note."
        ),
    )
    p.add_argument("--kind", action="append", default=[],
                   choices=["youtube", "podcast", "rss"],
                   help="Restrict to one kind (repeatable)")
    p.add_argument("--limit", type=int, help="Cap feeds ingested")
    p.add_argument("--verbose", "-V", action="store_true")
    p.set_defaults(func=_cmd_ingest_site_feeds)

    p = sub.add_parser(
        "ingest-site-youtube",
        help=(
            "Enumerate every YouTube channel in site_links via yt-dlp (no "
            "video download) and upsert one sermon per video. Replaces the "
            "deprecated YouTube Atom feed path."
        ),
    )
    p.add_argument("--min-source-count", type=int, default=2,
                   help="Only channels linked from >=N pages (default 2)")
    p.add_argument("--max-items", type=int, default=200,
                   help="Cap videos per channel (default 200)")
    p.add_argument("--limit", type=int, help="Cap channels processed")
    p.add_argument("--redo", action="store_true",
                   help="Re-process channels already marked imported")
    p.add_argument("--enrich-dates", dest="enrich_dates",
                   action="store_true", default=True,
                   help="(default) Backfill sermon_date/duration per new video "
                        "via yt-dlp android client; adds ~1-2s per video.")
    p.add_argument("--no-enrich-dates", dest="enrich_dates",
                   action="store_false",
                   help="Skip per-video date enrichment; sermons will have "
                        "sermon_date=NULL (fixable later with backfill-youtube-dates).")
    p.add_argument("--verbose", "-V", action="store_true")
    p.set_defaults(func=_cmd_ingest_site_youtube)

    p = sub.add_parser(
        "backfill-youtube-dates",
        help=(
            "Fill sermon_date / duration_seconds for existing YouTube-sourced "
            "sermons that were ingested without dates. Uses the yt-dlp android "
            "client to bypass YouTube's web-scraping bot block."
        ),
    )
    p.add_argument("--limit", type=int, help="Cap sermons processed")
    p.add_argument("--verbose", "-V", action="store_true")
    p.set_defaults(func=_cmd_backfill_youtube_dates)

    p = sub.add_parser(
        "run-pipeline",
        help=(
            "End-to-end: crawl-focused -> extract-sites -> ingest-site-links "
            "-> resolve-site-feeds -> ingest-site-feeds. Each step runs as a "
            "subprocess so logs are easy to grep; fails fast on non-zero exit."
        ),
    )
    p.add_argument("--limit", type=int, default=25,
                   help="Sites to crawl (default 25)")
    p.add_argument("--name-contains", action="append", default=["church"],
                   metavar="TOKEN",
                   help="Filter crawl plan to name/url tokens (default: 'church')")
    p.add_argument("--concurrency", type=int, default=2)
    p.add_argument("--per-site-concurrency", type=int, default=4)
    p.add_argument("--site-timeout", type=float, default=180.0)
    p.add_argument("--page-timeout", type=int, default=20)
    p.add_argument("--min-source-count", type=int, default=2,
                   help="Min source_count for resolve-site-feeds (default 2)")
    p.add_argument("--skip-crawl", action="store_true",
                   help="Skip the crawl step (pipeline starts at extract-sites)")
    p.add_argument("--skip-youtube", action="store_true",
                   help="Skip the yt-dlp YouTube channel enumeration step")
    p.add_argument("--yt-max-items", type=int, default=100,
                   help="Max videos to fetch per YouTube channel (default 100)")
    p.add_argument("--fetch-transcripts", action="store_true",
                   help="After ingest, pull YouTube captions for new sermons")
    p.add_argument("--transcript-limit", type=int, default=50,
                   help="Cap transcripts fetched per pipeline run (default 50)")
    p.set_defaults(func=_cmd_run_pipeline)

    p = sub.add_parser(
        "load-cross-refs",
        help="Load OpenBible.info verse-to-verse cross-references (CC-BY 4.0)",
    )
    p.add_argument("--path",
                   help="Path to a tab-delimited cross_references file (skips download)")
    p.add_argument("--refresh", action="store_true",
                   help="Force re-download even if the cached file exists")
    p.add_argument("--dry-run", action="store_true",
                   help="Parse and count without writing to the database")
    p.set_defaults(func=_cmd_load_cross_refs)

    p = sub.add_parser(
        "load-rcl",
        help="Load Revised Common Lectionary readings from Vanderbilt",
    )
    p.add_argument("--path", help="Path to a local RCL CSV (skips download)")
    p.add_argument("--year", help="Liturgical year slug, e.g. 2025-26 (Year A)")
    p.add_argument("--cycle", required=True, choices=("A", "B", "C", "a", "b", "c"),
                   help="RCL cycle letter (A/B/C)")
    p.add_argument("--season", default="all",
                   help="Season filter for download (default 'all')")
    p.add_argument("--refresh", action="store_true",
                   help="Force re-download even if the cached CSV exists")
    p.add_argument("--dry-run", action="store_true",
                   help="Parse and count without writing")
    p.set_defaults(func=_cmd_load_rcl)

    p = sub.add_parser(
        "load-isbe",
        help="Load ISBE 1915 encyclopedia entries + scripture refs (public domain)",
    )
    p.add_argument("--path",
                   help="Path to a local JSON cache, HTML file, or directory of HTML "
                        "(skips CCEL fetch)")
    p.add_argument("--refresh", action="store_true",
                   help="Force re-fetch from CCEL and rebuild the JSON cache")
    p.add_argument("--limit-fetch", type=int,
                   help="Cap the number of CCEL letter pages fetched (dev only)")
    p.add_argument("--dry-run", action="store_true",
                   help="Parse and count without writing")
    p.set_defaults(func=_cmd_load_isbe)

    p = sub.add_parser(
        "yt-stats",
        help=(
            "Refresh YouTube engagement stats (subscriber/view/video counts) "
            "for churches whose rss_feed_url is a YouTube Atom feed"
        ),
        description=(
            "Calls the YouTube Data API v3 channels.list endpoint in batches "
            "of 50. Requires YOUTUBE_API_KEY (or CHURCH_DATA_YOUTUBE_API_KEY) "
            "in the environment. Free-tier daily quota is 10,000 units and "
            "each call costs 1 unit, so a full refresh of every AU church "
            "with a YouTube feed fits comfortably in one day."
        ),
    )
    p.add_argument("--limit", type=int, help="Cap the number of channels refreshed")
    p.add_argument("--since-hours", type=float, default=24.0,
                   help="Skip channels with a stats row newer than this (default 24)")
    p.add_argument("--channel-id", help="Target a single channel by UC-id")
    p.add_argument("--church-id", type=int, help="Target a single church by id")
    p.add_argument("--dry-run", action="store_true",
                   help="Show the refresh plan without calling the API")
    p.set_defaults(func=_cmd_yt_stats)

    p = sub.add_parser(
        "fetch-transcripts",
        help=(
            "Download YouTube captions for sermons via yt-dlp "
            "(subtitles only, no video download)"
        ),
        description=(
            "For every sermon whose source_link/audio_url is a YouTube "
            "watch URL, pull captions via yt-dlp's subtitle endpoint "
            "(``--skip-download --write-subs --write-auto-subs``), parse "
            "them into plain text + timestamped segments, and store the "
            "result in sermon_transcripts. Manually uploaded subtitles "
            "are preferred over auto-generated, and English variants "
            "(en-AU, en-GB, en-US, en) are preferred over other "
            "languages. Re-runs skip sermons that already have a "
            "transcript row unless --force is set; a configurable "
            "--sleep between calls avoids triggering YouTube rate "
            "limits on bulk backfills."
        ),
    )
    p.add_argument("--church-id", type=int,
                   help="Target a single church by id")
    p.add_argument("--limit", type=int,
                   help="Cap the number of sermons processed")
    p.add_argument("--force", action="store_true",
                   help="Re-fetch even if a sermon_transcripts row exists")
    p.add_argument("--sleep", type=float, default=1.0,
                   help="Seconds to sleep between calls (default 1.0)")
    p.add_argument("--dry-run", action="store_true",
                   help="Show the plan without calling yt-dlp")
    p.set_defaults(func=_cmd_fetch_transcripts)

    p = sub.add_parser("dashboard", help="Launch the Streamlit dashboard")
    p.set_defaults(func=_cmd_dashboard)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(getattr(args, "verbose", False))
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
